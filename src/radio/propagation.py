"""Per-link propagation for the warehouse. Finite planes use a single specular bounce."""
import math
import cmath
from common.protocol import check, digest


def blocked(a,b,bounds):
    if len(bounds)==5:
        center,axes,(w,h),low,high = bounds
        def local(p):
            x,y = p[0]-center[0],p[1]-center[1]
            return [x*c+y*s for c,s in axes]+[p[2]]
        a,b,bounds = local(a),local(b),[-w,-h,low,w,h,high]
    lo,hi = 0.,1.
    for p,q,L,H in zip(a,b,bounds[:3],bounds[3:],strict=True):
        if abs(q-p)<1e-12:
            if not L<=p<=H:
                return False
            continue
        u,v = (L-p)/(q-p),(H-p)/(q-p)
        lo,hi = max(lo,min(u,v)),min(hi,max(u,v))
        if lo>hi:
            return False
    return True


def bounce(a,b,plane,boxes=()):
    """Image-source path on a finite, axis-aligned rectangular surface."""
    i = plane["axis"]
    x = plane["at_m"]
    if (a[i]-x)*(b[i]-x)<=0:
        return None
    mirror = list(a)
    mirror[i] = 2*x-a[i]
    t = (x-mirror[i])/(b[i]-mirror[i])
    p = [u+t*(v-u) for u,v in zip(mirror,b)]
    p[i] = x
    other = [p[j] for j in range(3) if j!=i]
    if not all(lo<=v<=hi for v,(lo,hi) in zip(other,plane["span_m"],strict=True)):
        return None
    if any(blocked(a,p,box) or blocked(p,b,box) for box in boxes):
        return None
    return dict(point_m=p,length_m=math.dist(mirror,b),material=plane["material"])


def reflection(material,cosine,fc):
    """TE Fresnel reflection of a dielectric half-space, Gaussian roughness."""
    epsilon = material["epsilon_r"]-1j*material["conductivity_s_m"]/(2*math.pi*fc*8.8541878128e-12)
    root = cmath.sqrt(epsilon-1+cosine*cosine)
    coeff = (cosine-root)/(cosine+root)
    rough = 4*math.pi*fc*material["roughness_mm"]*.001*cosine/299792458
    return coeff*math.exp(-.5*rough**2)


def validate(cfg):
    rf = cfg.get("propagation")
    if rf is not None:
        check(rf["mode"] in ("statistical","ray"),"Propagation mode")
        check(type(rf["coherence_ms"]) is int and rf["coherence_ms"]>0 and
              0<=rf["obstacle_db"]<=100 and 0<=rf["shadow_db"]<=30,"Channel parameters")
        materials = rf.get("materials",{})
        check(not materials or (cfg.get("device") and rf.get("carrier_hz") and
              not set(materials).intersection(rf["coefficients"])),"Ambiguous reflection model")
        for material in materials.values():
            check(material["epsilon_r"]>=1 and material["conductivity_s_m"]>=0 and
                  material["roughness_mm"]>=0,"Invalid dielectric")
        check(all(0<=v<=120 for v in rf.get("obstruction_db",{}).values()),"Obstruction loss")
        check(all(k in materials and 0<=v<=120 for k,v in rf.get("reflection_extra_db",{}).items()),
              "Invalid reflection correction")
        for plane in rf["planes"]:
            check(plane["axis"] in (0,1,2) and math.isfinite(plane["at_m"]) and
                  len(plane["span_m"])==2 and all(l<h for l,h in plane["span_m"]) and
                  (plane["material"] in materials or 0<abs(rf["coefficients"].get(plane["material"],0))<=1),"Reflector geometry or material")
        check(rf["mode"]!="ray" or rf["planes"],"Ray mode requires at least one surface")
    profile = cfg.get("radio_profile")
    if profile is not None:
        numeric = [*profile["clock_ppm"],*profile["antenna_ns"],profile["snr_db"],
                   profile["jitter_ns"],profile["threshold"],profile.get("sync_min",.08)]
        check(all(type(v) in (int,float) and math.isfinite(v) for v in numeric),"Receiver values")
        check(len(profile["clock_ppm"])==2 and max(map(abs,profile["clock_ppm"]))<1000 and
              len(profile["antenna_ns"])==2 and min(profile["antenna_ns"])>=0 and
              -60<=profile["snr_db"]<=150 and 0<=profile["jitter_ns"]<100 and
              0<profile["threshold"]<=1,"Receiver profile")


def link(a,b,obstacles,rf,seed,names,now):
    d = math.dist(a,b)
    hidden = [name for name,box in obstacles.items() if blocked(a,b,box)]
    if not rf:
        return hidden,{}
    window,rem = divmod(now,rf["coherence_ms"]*1_000_000)
    frac = rem/(rf["coherence_ms"]*1_000_000)
    def draw(index):
        return int(digest((seed,names,index,"shadow"))[:8],16)/2**31-1
    shadow = rf["shadow_db"]*((1-frac)*draw(window)+frac*draw(window+1))
    attenuation = sum(rf.get("obstruction_db",{}).get(name.rstrip("0123456789"),rf["obstacle_db"])
                      for name in hidden)
    paths = []
    if rf["mode"]=="ray":
        for plane in rf["planes"]:
            ray = bounce(a,b,plane,obstacles.values())
            if ray:
                scale = d/max(ray["length_m"],1e-9)
                key = ray["material"]
                if key in rf.get("materials",{}):
                    cosine = abs(a[plane["axis"]]-plane["at_m"])/math.dist(a,ray["point_m"])
                    coeff = reflection(rf["materials"][key],cosine,rf["carrier_hz"])
                    coeff *= 10**(-rf.get("reflection_extra_db",{}).get(key,0)/20)
                    ray.update(gain=abs(coeff)*scale,phase_rad=cmath.phase(coeff),cosine=cosine)
                else:
                    ray["gain"] = rf["coefficients"][key]*scale
                paths.append(ray)
    direct = 10**(-attenuation/20)
    relative = direct**2+sum(p["gain"]**2 for p in paths)
    return hidden,dict(paths=paths,direct=direct,shadow_db=shadow,
                       loss_db=shadow-10*math.log10(max(relative,1e-20)),
                       block_seed=int(digest((seed,names,window,"cir"))[:8],16))


def power(a,b,mac,channel_loss_db=0.):
    return (mac["tx_dbm"]-mac["reference_loss_db"]-channel_loss_db-
            10*mac["path_exponent"]*math.log10(max(.1,math.dist(a,b))))


def captured(item,active,points,mac,losses):
    """All three transmissions must meet the receiver's SINR threshold."""
    a,b = item["pair"]
    ratios = []
    for reverse in (False,True):
        tx,rx = (b,a) if reverse else (a,b)
        wanted = power(points[tx],points[rx],mac,losses[item["pair"]])
        interference = 10**(mac["noise_dbm"]/10)
        for other in active:
            if other is not item:
                src = other["pair"][int(reverse)]
                interference += 10**(power(points[src],points[rx],mac,losses.get((src,rx),losses.get((rx,src),0.)))/10)
        ratios.append(wanted-10*math.log10(interference))
    return min(ratios)
