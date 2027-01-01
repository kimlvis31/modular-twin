"""Packet-time DS-TWR. A phase starts only for exchanges that survived the previous one."""
import math
import random

from common.protocol import check, digest
from radio.device import AIR_NS
from radio.event_rt import ray_rows
from radio.propagation import link, power

C = .299792458  # m/ns
AIR = 131283  # ceil(262144 / 1.9968 GHz) ns for HPRF, 32 bytes


def stream(seed, pair, t, name):
    return int(digest([seed,sorted(pair),t,name])[:8],16)


def path(world, cfg, seed, tx, rx, t, mode):
    points,boxes = world.at(t)
    a,b = points[tx],points[rx]
    arrival = t+round(math.dist(a,b)/C)
    b = world.at(arrival)[0][rx]
    owners = getattr(world,"owners",{})
    endpoints = (owners.get(tx,tx),owners.get(rx,rx))
    obstacles = {k:v for k,v in boxes.items() if k not in endpoints}
    if hasattr(getattr(world,"timeline",None),"obstacles"):
        obstacles.update(world.timeline.obstacles(a,b))
    hidden,rf = link(a,b,obstacles,cfg["propagation"],seed,sorted((tx,rx)),world.start_s*10**9+t)
    channel = ("nlos" if hidden else "los") if mode=="auto" else mode
    if mode in ("los","nlos") and cfg["propagation"]["mode"]=="ray":
        rf["direct"] = float(mode=="los")
        relative = rf["direct"]**2+sum(p["gain"]**2 for p in rf["paths"])
        rf["loss_db"] = rf["shadow_db"]-10*math.log10(max(relative,1e-20))
    return a,b,hidden,rf,channel


def intervals(legs, rate):
    # Subtract the common time origin before computing clock products.
    p,r,f = legs
    ra = (r["tx_ns"]-p["tx_ns"]+r["delay_ns"])*rate[0]
    rb = (f["tx_ns"]-r["tx_ns"]+f["delay_ns"])*rate[1]
    da = (f["tx_ns"]-r["tx_ns"]-r["delay_ns"])*rate[0]
    db = (r["tx_ns"]-p["tx_ns"]-p["delay_ns"])*rate[1]
    return [ra,rb,da,db],max(0.,(ra*rb-da*db)/(ra+rb+da+db))


def account(stats,item):
    """Count only the legs that the serial MAC actually admitted."""
    for leg in item["legs"]:
        name,status = leg["name"],leg["status"]
        if leg.get("fallback"):
            stats["fallback"] += 1
            stats["rescued"] += int(status=="ok")
            if leg["decoder_used"]=="rake":
                stats["rake_attempts"] += 1
                stats["rake_rescued"] += int(status=="ok")
        stats["packets"] += 1
        if leg.get("crc_checked"):
            stats["crc_checked"] += 1
            stats["crc_passed"] += int(leg["crc_ok"])
        stats[name] += 1
        stats[name+"_fail"] += int(status!="ok")
        stats["packet_ok"] += int(status=="ok")
        stats["bits"] += leg.get("bits",0)
        stats["bit_errors"] += leg.get("bit_errors",0)
        stats["decoded_packets"] += int("bits" in leg)
        if status=="below_threshold":
            stats[status] += 1


def _events(net,world,senders,index,name,air):
    """Trace a TX at its own timestamp, including paths to other listening radios."""
    cfg = net.cfg
    mac = cfg["mac"]
    base = world.start_s*10**9
    i = index%2
    shots = [(t,item["pair"][i],item["pair"][1-i],item) for item,t in senders]
    shots.sort(key=lambda shot:shot[0])
    paths = {}
    for t in sorted({shot[0] for shot in shots}):
        txs = [src for at,src,_,_ in shots if at==t]
        rxs = [dst for at,_,dst,_ in shots if abs(at-t)<air]
        response = yield "trace",(base+t,txs,rxs)
        for (tx,rx),row in response.items():
            paths[t,tx,rx] = row
    jobs,waiting = [],[]
    for t,tx,rx,item in shots:
        a,b,rf = paths[t,tx,rx]
        pair = item["pair"]
        d = math.dist(a,b)
        model = "los" if rf["los"] else "nlos"
        # NLOS does not identify a particular blocking object.
        if index==0:
            item.update(channel=model,obstacles=[],propagation=rf,distance_m=d)
        seeds = {k+"_seed":stream(net.seed,pair,base+t,k) for k in ("payload","noise","jitter","drop")}
        arrival = None if rf["first_ns"] is None else t+math.ceil(rf["first_ns"])
        address = stream(0,pair,index,"address")
        leg = dict(name=name,scene_ns=base+t,tx=tx,rx=rx,tx_ns=t,tx_m=a,rx_m=b,address=address,
                   arrival_ns=arrival,distance_m=d,channel=model,air_ns=air,propagation=rf,
                   obstacles=[],interferers=[],snr_db=None,sinr_db=None,**seeds)
        ideal = cfg.get("reception_model") == "ideal"
        if "reception_model" in cfg:
            leg.update(reception_model=cfg["reception_model"],crc_checked=False)
        item["legs"].append(leg)
        if rf["loss_db"] is None:
            leg["status"] = "no_signal"
            continue
        snr = mac["tx_dbm"]-mac["noise_dbm"]-rf["loss_db"]
        interference = 0.
        for at,src,_,other in shots:
            if other is item or abs(at-t)>=air:
                continue
            cross = paths[at,src,rx][2]
            if cross["loss_db"] is None:
                continue
            interference += (1-abs(t-at)/air)*10**((rf["loss_db"]-cross["loss_db"])/10)
            leg["interferers"].append(dict(tx=src,offset_ns=at-t,rays=ray_rows(cross),
                seed=stream(net.seed,other["pair"],base+at,"payload"),
                address=stream(0,other["pair"],index,"address")))
        leg.update(snr_db=snr,sinr_db=-10*math.log10(10**(-snr/10)+interference))
        if not ideal and seeds["drop_seed"]/2**32 < cfg["loss" if rf["los"] else "occluded_loss"]:
            leg["status"] = "dropout"
            continue
        opts = dict(cfg["radio_profile"],**seeds,mode="sionna",scene_ns=base+t,
                    channel_number=cfg["device"]["channel"],address=address,rays=ray_rows(rf),
                    noise_relative_db=mac["noise_dbm"]-mac["tx_dbm"],
                    interferers=leg["interferers"])
        jobs.append((d,model,opts))
        waiting.append(leg)
    return jobs,waiting


def _legacy_jobs(net,world,senders,index,name,air,start):
    cfg,seed = net.cfg,net.seed
    mac,device,profile = cfg.get("mac"),cfg.get("device"),cfg["radio_profile"]
    waves = bool(device and mac["interference"]=="waveform")
    i = index%2
    jobs,waiting = [],[]
    for item,t in senders:
        pair = item["pair"]
        tx,rx = pair[i],pair[1-i]
        a,b,hidden,rf,channel = path(world,cfg,seed,tx,rx,t,net.channel)
        distance = math.dist(a,b)
        if index==0:
            item.update(channel=channel,obstacles=hidden,propagation=rf,distance_m=distance)
        snr = profile["snr_db"]-rf["loss_db"]
        interference = 0.
        interferers = []
        if mac:
            source = power(a,b,mac,rf["loss_db"])
            if profile.get("snr_source","mac")=="mac":
                snr = source-mac["noise_dbm"]
            for other,at in senders:
                if start is None or other is item:
                    continue
                overlap = max(0.,1-abs(t-at)/air)
                if overlap:
                    src = other["pair"][i]
                    u,v,_,cross,_ = path(world,cfg,seed,src,rx,at,net.channel)
                    relative = power(u,v,mac,cross["loss_db"])-source
                    interference += overlap*10**(relative/10)
                    if waves:
                        other_seed = stream(seed,other["pair"],world.start_s*10**9+at,"payload")
                        interferers.append(dict(seed=other_seed,address=stream(0,other["pair"],index,"address"),
                                                distance_m=math.dist(u,v),offset_ns=at-t,
                                                relative_db=relative,direct=cross["direct"],paths=cross["paths"]))
        sinr = -10*math.log10(10**(-snr/10)+interference)
        scene_ns = world.start_s*10**9+t
        seeds = {k+"_seed":stream(seed,pair,scene_ns,k) for k in ("payload","noise","jitter","drop")}
        leg = dict(name=name,scene_ns=scene_ns,tx=tx,rx=rx,tx_ns=t,tx_m=a,rx_m=b,arrival_ns=t+round(distance/C),
                   distance_m=distance,snr_db=snr,sinr_db=sinr,channel=channel,obstacles=hidden,
                   propagation=rf,air_ns=air,interferers=interferers,**seeds)
        item["legs"].append(leg)
        loss = cfg["occluded_loss"] if hidden else cfg["loss"]
        if cfg["propagation"]["mode"]=="ray" and not rf["direct"] and not rf["paths"]:
            status = "no_signal"
        elif mac and not waves and sinr<mac["min_sinr_db"]:
            status = "below_threshold" if snr<mac["min_sinr_db"] else "interference"
        elif seeds["drop_seed"]/2**32<loss:
            status = "dropout"
        else:
            opts = {**profile,**rf,**seeds,"mode":cfg["propagation"]["mode"],
                    "sync_min":profile.get("sync_min",.08),"snr_db":sinr}
            if device:
                opts.update(channel_number=device["channel"],address=stream(0,pair,index,"address"),
                            interferers=interferers,
                            snr_db=snr if waves else sinr)
            jobs.append((distance,channel,opts))
            waiting.append(leg)
            continue
        leg["status"] = status
    return jobs,waiting


def transmit(net,world,active,start):
    return drive([events(net,world,active,start)],net.measure)[0]


def drive(streams,measure):
    """Advance each independent condition to its next confirmed radio operation."""
    live = dict(enumerate(streams))
    answers = [None]*len(streams)
    while live:
        traces,receives = {},{}
        for i,stream in list(live.items()):
            try:
                kind,job = stream.send(answers[i])
            except StopIteration as done:
                answers[i] = done.value
                del live[i]
                continue
            (traces if kind=="trace" else receives)[i] = job
        if traces:
            tracer = measure.tracer
            jobs = list(traces.values())
            values = (tracer.many(jobs) if hasattr(tracer,"many")
                      else [tracer.trace(*job) for job in jobs])
            for i,value in zip(traces,values,strict=True):
                answers[i] = value
        if receives:
            jobs = [job for group in receives.values() for job in group]
            batch = getattr(measure,"packets",None)
            results = batch(jobs) if callable(batch) else [measure.packet(*job) for job in jobs]
            check(len(results)==len(jobs),"Incomplete receiver batch")
            offset = 0
            for i,group in receives.items():
                answers[i] = results[offset:offset+len(group)]
                offset += len(group)
    return answers


def ideal_times(cfg,poll):
    """Nominal TX clock. The reply offsets do not use propagation or decoder latency."""
    a,b = (1+x*1e-6 for x in cfg["radio_profile"]["clock_ppm"])
    response = poll+AIR_NS+math.ceil(100000/b)
    final = response+AIR_NS+math.ceil(150000/a)
    return poll,response,final


def events(net,world,active,start):
    """A None start denotes non-overlapping single-transmitter slots.
    In that case the MAC accounts for each result when its grant is confirmed.
    """
    cfg,seed = net.cfg,net.seed
    profile = cfg["radio_profile"]
    device = cfg.get("device")
    air = AIR_NS if device else AIR
    rt = bool(cfg.get("rt_events"))
    ideal = rt and cfg.get("reception_model")=="ideal"
    if rt:
        check(start is not None and net.channel=="auto","RT requires a timestamp and the automatic channel")
    rate = [1+x*1e-6 for x in profile["clock_ppm"]]
    for item in active:
        item.update(legs=[],next_ns=item["at_ns"] if start is None else start)
    for index,name in enumerate(("poll","response","final")):
        i = index%2
        senders = [(item,item.pop("next_ns")) for item in active if "next_ns" in item]
        if not senders:
            break
        if rt:
            jobs,waiting = yield from _events(net,world,senders,index,name,air)
        else:
            jobs,waiting = _legacy_jobs(net,world,senders,index,name,air,start)
        if jobs:
            results = yield "receive",jobs
            for leg,result in zip(waiting,results,strict=True):
                check(result["air_ns"]==air,"Unexpected waveform duration")
                leg.update(result)
        for item,t in senders:
            leg = item["legs"][-1]
            status = leg["status"]
            if ideal and index<2:
                item["next_ns"] = ideal_times(cfg,item["at_ns"])[index+1]
            if status!="ok":
                item.setdefault("failure",status)
                item["status"] = ("unavailable" if ideal
                                  else "collision" if status=="interference" else "lost")
                continue
            jitter = random.Random(leg["jitter_seed"]).gauss(0,profile["jitter_ns"])
            delay = max(0.,leg["tof_ns"]+sum(profile["antenna_ns"])+jitter)
            leg.update(delay_ns=delay,rx_ns=t+round(delay))
            if rt:
                # Estimated timestamps are measurements. They must not advance the simulation clock.
                leg["rx_ns"] = max(leg["arrival_ns"],t+math.ceil(delay))
                leg["rx_end_ns"] = leg["rx_ns"]+air
            if ideal and (index<2 or "failure" in item):
                continue
            if index<2:
                turn = (100000 if index==0 else 150000)/rate[1-i]
                item["next_ns"] = (leg["rx_end_ns"]+math.ceil(turn) if rt
                                   else t+round(delay+air+turn))
            else:
                clock,tof = intervals(item["legs"],rate)
                item.update(status="ok",reading_m=tof*C,tof_ns=tof,clock_intervals_ns=clock,
                            leg_ns=[l["delay_ns"] for l in item["legs"]],completed_ns=leg["rx_end_ns"] if rt else t+math.ceil(delay)+air)
    if start is not None:
        for item in active:
            account(net.stats,item)
