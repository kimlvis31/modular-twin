"""Compatibility exchanges for non-site, synthetic demo fixtures only."""
import math
import random
from common.protocol import check
from radio.device import AIR_NS
from radio.propagation import link, power
from network.packets import AIR, C, stream, path, drive, account


def intervals(legs, rate):
    # Subtract the common time origin before computing clock products.
    p,r,f = legs
    ra = (r["tx_ns"]-p["tx_ns"]+r["delay_ns"])*rate[0]
    rb = (f["tx_ns"]-r["tx_ns"]+f["delay_ns"])*rate[1]
    da = (f["tx_ns"]-r["tx_ns"]-r["delay_ns"])*rate[0]
    db = (r["tx_ns"]-p["tx_ns"]-p["delay_ns"])*rate[1]
    return [ra,rb,da,db],max(0.,(ra*rb-da*db)/(ra+rb+da+db))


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


def events(net,world,active,start):
    """A None start denotes non-overlapping single-transmitter slots.
    In that case the MAC accounts for each result when its grant is confirmed.
    """
    cfg,seed = net.cfg,net.seed
    profile = cfg["radio_profile"]
    device = cfg.get("device")
    air = AIR_NS if device else AIR
    rate = [1+x*1e-6 for x in profile["clock_ppm"]]
    for item in active:
        item.update(legs=[],next_ns=item["at_ns"] if start is None else start)
    for index,name in enumerate(("poll","response","final")):
        i = index%2
        senders = [(item,item.pop("next_ns")) for item in active if "next_ns" in item]
        if not senders:
            break
        jobs,waiting = _legacy_jobs(net,world,senders,index,name,air,start)
        if jobs:
            results = yield "receive",jobs
            for leg,result in zip(waiting,results,strict=True):
                check(result["air_ns"]==air,"Unexpected waveform duration")
                leg.update(result)
        for item,t in senders:
            leg = item["legs"][-1]
            status = leg["status"]
            if status!="ok":
                item.setdefault("failure",status)
                item["status"] = "collision" if status=="interference" else "lost"
                continue
            jitter = random.Random(leg["jitter_seed"]).gauss(0,profile["jitter_ns"])
            delay = max(0.,leg["tof_ns"]+sum(profile["antenna_ns"])+jitter)
            leg.update(delay_ns=delay,rx_ns=t+round(delay))
            if index<2:
                turn = (100000 if index==0 else 150000)/rate[1-i]
                item["next_ns"] = t+round(delay+air+turn)
            else:
                clock,tof = intervals(item["legs"],rate)
                item.update(status="ok",reading_m=tof*C,tof_ns=tof,clock_intervals_ns=clock,
                            leg_ns=[l["delay_ns"] for l in item["legs"]],completed_ns=t+math.ceil(delay)+air)
    if start is not None:
        for item in active:
            account(net.stats,item)
