"""Compile typed pair-local adapters before loading executable plug-ins."""
from graphlib import TopologicalSorter
from copy import deepcopy
from types import MappingProxyType
from module_registry import discover
from twin_wire import check, digest, encode
from uwb_profile import SCHEMAS, OBS, STATE, RISK, REQUEST, RESOURCE

SIGNATURES = {
    "estimate": ({"observations":OBS},{"states":STATE}),
    "risk": ({"states":STATE},{"risks":RISK}),
    "policy": ({"states":STATE,"risks":RISK,"resources":RESOURCE},{"requests":REQUEST}),
}

DEFAULT = {
    "connections":{"estimate.observations":"input.observations","risk.states":"estimate.states",
                   "policy.states":"estimate.states","policy.risks":"risk.risks",
                   "policy.resources":"input.resources"},
    "outputs":{"states":"estimate.states","risks":"risk.risks","requests":"policy.requests"},
}


def resolve(selection, graph=None):
    registry = discover()
    if graph is None:
        check(selection.keys()==SIGNATURES.keys(),"Expected estimate, risk and policy")
        graph = DEFAULT
    check(set(graph)=={"connections","outputs"}, "Graph fields")
    edges, outputs = graph["connections"], graph["outputs"]
    sources = {"input.observations":OBS,"input.resources":RESOURCE}
    targets, specs = {}, {}
    for node,name in sorted(selection.items()):
        check(node.isidentifier() and node!="input" and name in registry,"Invalid node or module")
        spec = specs[node] = registry[name]
        for side,ports in (("inputs",targets),("outputs",sources)):
            for port,schema in spec.metadata[side].items():
                check(port.isidentifier() and schema in SCHEMAS,"Unknown port schema")
                ports[node+"."+port] = schema
    check(edges.keys()==targets.keys(),"Missing or unexpected input")
    sinks = {"states":STATE,"risks":RISK,"requests":REQUEST}
    check(set(outputs)<=sinks.keys() and "requests" in outputs,"Graph sinks")
    deps = {node:set() for node in specs}
    for dest,src in edges.items():
        check(sources.get(src)==targets[dest],"Wrong ports for "+dest)
        parent = src.split(".")[0]
        if parent!="input":
            deps[dest.split(".")[0]].add(parent)
    for name,src in outputs.items():
        check(sources.get(src)==sinks[name],"Wrong graph output")
    return {node:specs[node] for node in TopologicalSorter(deps).static_order()}


def timing(cfg):
    # All configurable periods are in ms. Round requests up to the next boundary.
    defaults = dict(valid_ms=350,fixed_ms=600,high_ms=200,low_ms=900,unknown_ms=200)
    settings = cfg.get("timing",{})
    check(settings.keys()<=defaults.keys(),"Unknown time setting")
    values = defaults | settings
    check(all(type(v) is int and v>0 for v in values.values()),"Positive integer milliseconds")
    hz = cfg["rate_hz"]
    periods = {k[:-3]:(v*hz+999)//1000 for k,v in values.items() if k!="valid_ms"}
    if "timing" not in cfg:
        periods = dict(fixed=6,high=2,low=9,unknown=9)
    warnings = [k for k,n in periods.items() if n*1000>values["valid_ms"]*hz]
    return dict(valid_ns=values["valid_ms"]*1_000_000, periods=periods,
                periods_exceeding_validity=warnings)


class Pipeline:
    def __init__(self,names,specs,policy,cfg,seed,stack):
        self.names = names
        self.graph = cfg.get("graph",DEFAULT)
        self.nodes = {}
        self.timing = timing(cfg)
        for node,spec in specs.items():
            obj = spec.load()
            self.nodes[node] = obj,spec.metadata
            if hasattr(obj,"close"):
                stack.callback(obj.close)
            if hasattr(obj,"start"):
                obj.start(dict(radios=list(names),bodies=list(names),threshold_m=cfg["threshold_m"],
                               timing=deepcopy(self.timing),policy=policy),
                          int(digest([names,node,seed])[:8],16))

    def run(self,context,observations,free):
        ports = {"input.observations":observations,
                 "input.resources":dict(as_of_ns=context["t0_ns"],remaining_slots=free)}
        for node,(obj,meta) in self.nodes.items():
            if hasattr(obj,"on_boundary"):
                obj.on_boundary(MappingProxyType(dict(context,instance_id=node+"_"+"_".join(self.names))))
            inputs = {key:ports[self.graph["connections"][node+"."+key]] for key in meta["inputs"]}
            out = obj.step(MappingProxyType(deepcopy(inputs)))
            check(isinstance(out,dict) and out.keys()==meta["outputs"].keys(),"Adapter output")
            encode(out)
            for key,schema in meta["outputs"].items():
                SCHEMAS[schema][1](out[key])
                ports[node+"."+key] = out[key]
        result = dict(states=[],risks=[],requests=[],observations=observations)
        result.update({key:ports[src] for key,src in self.graph["outputs"].items()})
        for request in result["requests"]:
            check(request["pair"]==list(self.names) and request["issued_ns"]==context["t0_ns"] and
                  request["earliest_ns"]>=context["t1_ns"],"Request timing or pair")
        return result
