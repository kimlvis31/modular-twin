"""Resolve one trusted local provider per domain before opening any engines."""
import json
from functools import lru_cache
from pathlib import Path
from copy import deepcopy

from common.protocol import check
from core.registry import ModuleSpec

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = dict(physical="recorded",propagation="sionna_rt",transceiver="matlab",mcu="simple",
               wired="simple",controller="simple",wireless="simple",server="python",actuation="simple")
PROFILES = dict(uwb="dwm3001cdk",controller="generic_sbc",network="generic_ap",server="generic_server")


def catalog(folder,group,entry=None):
    check(group.isidentifier(),"Invalid group")
    found = {}
    for path in sorted((ROOT/folder/group).glob("*/metadata.json")):
        info = json.loads(path.read_text(encoding="utf8"))
        key = path.parent.name
        check(key.isidentifier() and info["id"]==key and info["domain"]==group and info["api"]==1,
              f"Incompatible manifest {path}")
        if entry:
            check((path.parent/entry).is_file(),f"Missing {entry} in {path.parent}")
        found[key] = ModuleSpec(path.parent,info)
    return found


@lru_cache(maxsize=64)
def provider(domain,name):
    spec = catalog("engines",domain,"engine.py").get(name)
    check(spec is not None,f"Unavailable {domain} engine {name}")
    return spec._import("engine")


def engine(cfg,domain):
    return provider(domain,cfg["system"]["engines"][domain])


def program(group,name):
    spec = catalog("modules",group,"adapter.py").get(name)
    check(spec is not None and (spec.directory/"module.py").is_file(),f"Invalid {group} program {name}")
    return spec


def prepare(cfg,args):
    live = getattr(args,"interactive",False)
    model = args.physics if live else "recorded"
    defaults = DEFAULT | dict(physical=model,actuation="isaac_sim" if model=="isaac" else "simple")
    if model=="isaac":
        defaults["physical"] = "isaac_sim"
    modules = dict(controller="baseline",server="baseline")
    selection = dict(engines=defaults.copy(),profiles=PROFILES.copy(),modules=modules,
                     interface="uart",connections={},options={},wifi={},wired={},clocks={})
    supplied = getattr(args,"system",None)
    if supplied:
        raw = json.loads(supplied)
        check(isinstance(raw,dict) and raw.keys()<=selection.keys(),"Unknown system setting")
        for k,value in raw.items():
            if isinstance(selection[k],dict):
                check(isinstance(value,dict),f"Invalid {k}")
                if k in ("profiles","engines","modules"):
                    check(value.keys()<=selection[k].keys(),f"Unknown {k} key")
                selection[k].update(value)
            else:
                selection[k] = value
    engines = selection["engines"]
    for group,key in engines.items():
        meta = catalog("engines",group,"engine.py").get(key)
        check(meta is not None,f"Unsupported {group} engine {key}")
        check(meta.metadata["checkpoint"] or not args.journal,f"{key} has no checkpoint support")
        check(getattr(provider(group,key),"create",None),f"Missing provider {key}")
    check(engines["physical"]==defaults["physical"],"Physical engine conflicts with motion source")
    check(engines["actuation"]!="isaac_sim" or model=="isaac","Isaac actuation requires live Isaac physics")
    specs = {}
    for group,key in selection["profiles"].items():
        profile = catalog("hardware",group).get(key)
        check(profile is not None,f"Unknown {group} profile")
        specs[group] = profile.metadata
    check(selection["interface"] in specs["uwb"]["ports"],"Unknown default physical port")
    check(selection["wifi"].keys()<=specs["network"]["defaults"].keys(),"Unknown Wi-Fi setting")
    check(selection["wired"].keys()<=specs["uwb"]["wired"].keys(),"Unknown wired setting")
    topics = set()
    for group,key in modules.items():
        spec = program(group,key)
        check(engines[group] in spec.metadata["engines"],"Incompatible module engine")
        topics.add(spec.metadata["topics"])
        check(not args.journal or spec.metadata.get("checkpoint"),"Program has no checkpoint support")
    check(len(topics)==1,"Incompatible controller and server message formats")
    selection["devices"] = specs
    selection["wifi"] = specs["network"]["defaults"] | selection["wifi"]
    selection["wired"] = specs["uwb"]["wired"] | selection["wired"]
    selection["version"] = 1
    cfg["system"] = selection
    check(cfg["device"]["channel"] in specs["uwb"]["channels"],"Unsupported UWB channel")
    cfg["hardware"] = deepcopy(specs["uwb"].get("radio",{})) | cfg["hardware"]
    for name,values in selection["clocks"].items():
        check(isinstance(values,dict) and values.keys()<={"ppm","offset_ns"} and
              type(values.get("ppm",0)) in (int,float) and abs(values.get("ppm",0))<1000000 and type(values.get("offset_ns",0)) is int,"Invalid clock")
    opts = selection["options"]
    for flag in ("initialize_ports","vehicle_commands","feedback_dependent"):
        check(type(opts.get(flag,True)) is bool,f"Invalid {flag}")
    if opts.get("local_brake_m") is not None:
        check(type(opts["local_brake_m"]) in (int,float) and opts["local_brake_m"]>0,
              "Expected positive brake threshold")
    for key,minimum in (("period_windows",0),("device_baud",1)):
        check(type(opts.get(key,1)) is int and opts.get(key,1)>=minimum,f"Invalid {key}")
    for setting in ("controller_ns","server_ns","actuation_ns","mcu_ns"):
        delay = selection["options"].get(setting,0)
        check(type(delay) is int and delay>=0,"Invalid device delay")
    return selection


def topology(cfg,inventory):
    system = cfg["system"]
    hw = system["devices"]
    ports = hw["uwb"]["ports"]
    capacities = hw["controller"]["ports"]
    anchors = {n:r["host"] for n,r in inventory.items() if r["role"]=="anchor"}
    check(system["clocks"].keys()<=set(inventory)|set(anchors.values())|{"server"},"Unknown clock owner")
    check(system["connections"].keys()<=anchors.keys(),"Unknown anchor in connection list")
    links,used = {},set()
    for host in sorted(set(anchors.values())):
        for i,n in enumerate(sorted(k for k,v in anchors.items() if v==host),1):
            item = system["connections"].get(n,{})
            check(isinstance(item,dict) and item.keys()<={"port","index","connected","offline"}
                  and type(item.get("connected",True)) is bool,"Invalid port setting")
            offline = item.get("offline",[])
            check(isinstance(offline,list) and all(isinstance(row,list) and len(row)==2
                  and all(type(t) is int for t in row) and 0<=row[0]<row[1] for row in offline),
                  "Invalid port outage")
            port = item.get("port",system["interface"])
            check(port in ports,"Unsupported physical port")
            bus = ports[port]["bus"]
            index = item.get("index",i)
            check(type(index) is int and 1<=index<=capacities[bus],"Port out of range")
            endpoint = f"{host}.{bus}{index}"
            check(endpoint not in used,"Duplicate controller port")
            used.add(endpoint)
            links[n] = dict(port=port,bus=bus,endpoint=endpoint,host=host,
                            connected=item.get("connected",True),offline=offline)
    return links

def validate_site(cfg,scene):
    mcu = engine(cfg,"mcu")
    inventory = {n:dict(host=r["device"],role="anchor" if r["device"].startswith("forklift") else "tag")
                 for n,r in scene["radio_scene"]["modules"].items()}
    links = topology(cfg,inventory)
    for n,clock in cfg["system"]["clocks"].items():
        if n in inventory:
            cfg["hardware"]["chips"][n] = mcu.clock_settings(clock)
    engine(cfg,"wired").create(cfg,links)
    engine(cfg,"wireless").create(cfg,cfg["seeds"][0])
    return links
