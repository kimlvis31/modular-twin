"""Build portable Z-up warehouse stages. Python 3.12+, stdlib, Node 22+ for DWG."""
import argparse
import collections
import csv
import hashlib
import itertools
import json
import math
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[2]
DATA = PROJECT / 'datasets'
A05 = DATA / 'A05_Footwear_WMS'
LIB = ROOT / 'library'
TABLES = ROOT / 'tables'
PALETTE = dict(concrete='a4b1b5', wall='ced9db', dark='192835', tyre='202a32', steel='536677',
               trim='8799a2', orange='f48b26', amber='ffbf28', red='cc4336', blue='196593',
               cyan='12bfba', teal='117e83', lime='d4ec3c', white='f6f5e8', skin='ad694a',
               wood='bc8754', deck='e5b77a', box='ca9159', paper='ece8d8', lane='83969d',
               bay='91aaaa', road='657983', navy='243f5d', mint='78cbbb')
SOURCES = {}
MODEL = {}
CATALOG = {}
SCENES = {}

def source(p):
    SOURCES[p.relative_to(PROJECT).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return p

def table(name, rows):
    with (TABLES / (name+'.csv')).open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerows(rows)

def num(x):
    return str(round(float(x), 6))

def vec(p):
    return '(' + ', '.join(map(num, p)) + ')'

def color(key):
    return [(int(PALETTE[key][i:i+2],16)/255)**2.2 for i in (0,2,4)]

class Stage:
    def __init__(self, name, scene=False):
        self.name, self.scene, self.n = name, scene, 0
        self.draw = MODEL[name] = []
        self.offsets = [(0,0,0)]
        self.groups = []
        self.materials = set()
        self.lines = ['#usda 1.0','(',f'    defaultPrim = "{name}"','    metersPerUnit = 1',
                      '    upAxis = "Z"','    timeCodesPerSecond = 60',')','',f'def Xform "{name}"','{']
        self.level = 1
        if scene:
            self.put('def DomeLight "Sky" {\n    float inputs:intensity = 520\n}')
            self.put('def DistantLight "Sun" {\n    float inputs:intensity = 1850\n    float inputs:angle = 4\n    float3 xformOp:rotateXYZ = (25, -32, 18)\n    uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]\n}')

    def put(self, line):
        self.lines.extend('    '*self.level+s for s in line.splitlines())

    def transform(self, p, rot=None, size=None):
        self.put('double3 xformOp:translate = '+vec(p))
        ops = ['translate']
        if rot:
            self.put('float3 xformOp:rotateXYZ = '+vec(rot))
            ops.append('rotateXYZ')
        if size:
            self.put('double3 xformOp:scale = '+vec(size))
            ops.append('scale')
        self.put('uniform token[] xformOpOrder = ['+', '.join('"xformOp:'+o+'"' for o in ops)+']')

    def group(self, name, p=(0,0,0), rot=None, rigid=False):
        self.groups.append(name)
        api = ' (prepend apiSchemas = ["PhysicsRigidBodyAPI"])' if rigid else ''
        self.put(f'def Xform "{name}"{api}\n{{')
        self.level += 1
        self.offsets.append(tuple(a+b for a,b in zip(self.offsets[-1],p)))
        self.transform(p,rot)
        if rigid:
            self.put('bool physics:kinematicEnabled = true')

    def end(self):
        if len(self.offsets)==self.level:
            self.offsets.pop()
            if self.groups:
                self.groups.pop()
        self.level -= 1
        self.put('}')

    def camera(self, name, position, rot, lens=30):
        self.put(f'def Camera "{name}"\n{{')
        self.level += 1
        self.transform(position,rot)
        self.put(f'float focalLength = {lens}\nfloat horizontalAperture = 36\nfloat verticalAperture = 24\nfloat2 clippingRange = (0.03, 800)')
        self.end()

    def shape(self, p, size, shade, name='', hit=False, rf=False, rot=None, kind='Cube', invisible=False):
        self.n += 1
        name = name or f'Part_{self.n:05d}'
        schemas = ['"PhysicsCollisionAPI"'] if hit else []
        if not invisible:
            schemas.append('"MaterialBindingAPI"')
        api = ' (prepend apiSchemas = ['+', '.join(schemas)+'])' if schemas else ''
        self.put(f'def {kind} "{name}"{api}\n{{')
        self.level += 1
        if kind == 'Cube':
            self.put('double size = 1')
        elif kind == 'Sphere':
            self.put('double radius = 0.5')
        else:
            self.put('double radius = 0.5\ndouble height = 1\nuniform token axis = "Z"')
        self.transform(p, rot, size)
        self.put('color3f[] primvars:displayColor = ['+vec(color(shade))+']')
        if rf:
            self.put('custom bool rf:occluder = true')
        if invisible:
            self.put('token visibility = "invisible"')
        else:
            self.materials.add(shade)
            self.put(f'rel material:binding = </{self.name}/Looks/{shade}>')
            self.draw.append([kind, [round(t+o,5) for t,o in zip(p,self.offsets[-1])], [round(t,5) for t in size], shade, rot])
            if self.name=='Forklift' and self.groups:
                self.draw[-1].append(self.groups[-1])
        self.end()

    def solid(self, p, size, shade, name='', rot=None):
        self.shape(p,size,shade,name,True,True,rot)

    def ref(self, model, name, p, yaw=0, repeat=False):
        base = 'library/' if self.scene else ''
        self.put(f'def Xform "{name}" (\n    prepend references = @./{base}{model}.usda@\n    instanceable = {str(repeat).lower()}\n)\n{{')
        self.level += 1
        self.transform(p, (0,0,yaw) if yaw else None)
        self.end()
        self.draw.append(['ref',model,[round(t,5) for t in p],yaw])

    def write(self):
        if self.level != 1:
            raise ValueError(self.name)
        # Bind within each reference root, so instancing and relocation preserve the finishes.
        self.put('def Scope "Looks"\n{')
        for shade in sorted(self.materials):
            metal,rough = {'trim':(.77,.28),'steel':(.78,.32),'dark':(.45,.36),
                'amber':(.23,.27),'orange':(.22,.34),'blue':(.28,.35),'tyre':(.0,.82),
                'teal':(.32,.31),'deck':(0,.78),'wood':(0,.8),'concrete':(.02,.54)}.get(shade,(0,.62))
            self.put(f'''    def Material "{shade}"
    {{
        token outputs:surface.connect = </{self.name}/Looks/{shade}/Paint.outputs:surface>
        def Shader "Paint"
        {{
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor = {vec(color(shade))}
            float inputs:roughness = {rough}
            float inputs:metallic = {metal}
            token outputs:surface
        }}
    }}''')
        self.put('}')
        self.end()
        folder = ROOT if self.scene else LIB
        (folder / (self.name+'.usda')).write_text('\n'.join(self.lines)+'\n',encoding='utf8',newline='\n')

def asset(name, bounds, origin, description):
    CATALOG[name] = dict(envelope_m=bounds, origin=origin, description=description,
                         source='Project procedural geometry', mass_kg=None, physics='static or kinematic proxy')
    return Stage(name)

def vehicle():
    s=asset('Forklift',[3.41,1.15,2.208],'ground below chassis center','+X forward, fork slots along X, editable lift and steering pivots')
    b=s.shape
    s.group('Chassis',rigid=True)
    s.solid((-.14,0,.48),(1.96,.94,.36),'dark','Frame')
    b((-.76,0,.82),(.76,1.04,.57),'amber','Counterweight',hit=True,rf=True,invisible=True)
    # Stacked rounded counterweight, with a separate collision envelope.
    for z,h,r,tint in [(.61,.15,.11,'dark'),(.88,.39,.13,'amber'),(1.083,.016,.13,'steel')]:
        b((-.76,0,z),(.76-2*r,1.04,h),tint)
        b((-.76,0,z),(.76,1.04-2*r,h-.0005),tint)
        for side in (-1,1):
            for x in (-1.14+r,-.38-r):
                b((x,side*(.52-r),z),(2*r,2*r,h-.001),tint,kind='Cylinder')
    b((-.84,0,1.12),(.58,.97,.05),'dark')
    b((-1.145,0,.69),(.035,1,.14),'steel')
    for side in (-1,1):
        y=.495*side
        b((-1.15,.35*side,.95),(.04,.17,.08),'red')
        b((-.78,.526*side,.83),(.5,.022,.115),'dark')
        b((.19,side*.46,.576),(.99,.145,.22),'amber')
        b((-.07,side*.502,.323),(.58,.14,.045),'trim')
        for j in range(8):
            b((-.32+.07*j,side*.51,.349),(.022,.116,.01),'tyre')
        b((.61,side*.472,.701),(.53,.172,.09),'amber')
        b((.6,side*.47,1.94),(.14,.175,.125),'tyre')
        b((.685,side*.47,1.94),(.024,.139,.08),'white')
        b((.51,side*.493,1.68),(.066,.07,.31),'amber')
        b((-.62,side*.492,1.143),(.48,.076,.06),'red')
        for x in [-.88,-.74,-.6]:
            b((x,.541*side,.83),(.047,.012,.112),'amber',rot=(0,26,0))
        for x in [-.78,.57]:
            b((x,y,1.56),(.06,.06,1.07),'dark')
        b((-.10,y,2.075),(1.5,.07,.09),'dark')
        for axle,x,r in [('Steer',-.76,.253),('Drive',.66,.315)]:
            # Pivot and wheel spin may be commanded independently by a future controller.
            s.group(axle+('L' if side>0 else 'R'),(x,side*.478,r))
            for rad,width,offset,tint in [(r,.182,0,'tyre'),(r*.64,.188,0,'trim'),(r*.4,.19,0,'steel'),(.052,.194,0,'amber')]:
                b((0,offset,0),(2*rad,2*rad,width),tint,rot=(90,0,0),kind='Cylinder')
            for i in range(24):
                a=math.tau*i/24
                b(((r-.008)*math.sin(a),0,(r-.008)*math.cos(a)),(.035,.178,.016),'dark',rot=(0,15*i,0))
            for i in range(6):
                a=math.tau*i/6
                b((r*.46*math.cos(a),side*.094,r*.46*math.sin(a)),(.032,.006,.032),'dark',rot=(90,0,0),kind='Cylinder')
            s.end()
    for x in (-.75,-.47,-.19,.09,.37,.59):
        b((x,0,2.085),(.09,1,.06),'dark')
    s.solid((-.09,0,2.04),(1.48,1.04,.045),'steel','Guard')
    b((-.52,0,2.163),(.1,.1,.09),'orange',kind='Cylinder')
    b((-.21,0,.78),(.33,.41,.27),'steel')
    b((-.17,0,.95),(.47,.55,.12),'tyre')
    b((-.41,0,1.21),(.1,.55,.54),'tyre',rot=(0,-10,0))
    b((.4,0,.98),(.085,.085,.6),'dark',rot=(0,-16,0),kind='Cylinder')
    for i in range(20):
        a=math.tau*i/20
        b((.31+.14*math.cos(a),.14*math.sin(a),1.28),(.024,.047,.024),'tyre',rot=(0,0,18*i))
    b((.31,0,1.28),(.028,.27,.024),'steel')
    b((.31,0,1.28),(.27,.028,.024),'steel')
    for i in range(3):
        b((.14+i*.072,-.31,1.035),(.019,.019,.25),'trim',kind='Cylinder')
        b((.14+i*.072,-.31,1.17),(.054,.054,.056),'dark',kind='Sphere')
    for i in range(5):
        b((-1.143,0,.78+i*.049),(.009,.47,.026),'dark')
    for side in (-1,1):
        s.solid((.92,side*.39,1.157),(.145,.106,1.95),'dark')
        b((.995,side*.39,1.16),(.02,.04,1.88),'trim')
        b((.92,side*.255,1.19),(.065,.065,1.54),'steel',kind='Cylinder')
        b((.92,side*.255,1.65),(.042,.042,.74),'trim',kind='Cylinder')
        b((.99,side*.314,1.17),(.025,.027,1.85),'tyre')
        b((.94,side*.314,2.012),(.133,.042,.133),'trim',rot=(90,0,0),kind='Cylinder')
        b((.62,side*.45,1.95),(.12,.15,.092),'white')
    b((.92,0,2.093),(.15,.87,.086),'dark')
    s.group('Lift')
    s.solid((1.071,0,.43),(.125,.95,.18),'steel')
    for side in (-1,1):
        y=side*.245
        s.solid((1.103,y,.265),(.062,.105,.46),'steel')
        s.solid((1.68,y,.075),(1.12,.105,.048),'steel','ForkL' if side>0 else 'ForkR')
    for j in range(-3,4):
        b((1.063,.135*j,.78),(.044,.032,.6),'steel')
    b((1.063,0,1.091),(.05,.91,.04),'steel')
    s.end()
    s.group('FrontTag',(.62,0,2.15))
    b((0,0,0),(.082,.104,.06),'cyan')
    s.end()
    # A compact hull covers the tyre sidewalls without closing the fork openings.
    b((-.05,0,.309),(1.99,1.14,.618),'dark','WheelEnvelope',hit=True,invisible=True)
    s.end()
    s.write()

def small_assets():
    s=asset('Pallet',[1,.96,.15],'base center','Two open fork channels, entry along X')
    for y in (-.424,0,.424):
        s.solid((0,y,.015),(1,.112,.03),'wood')
        for x in (-.442,0,.442):
            s.solid((x,y,.074),(.116,.112,.088),'wood')
    for x in (-.45,-.3,-.15,0,.15,.3,.45):
        s.solid((x,0,.134),(.1,.96,.032),'deck')
    s.write()
    for name,shade in [('Paper','paper'),('Freight','box')]:
        s=asset(name,[1,.96,1.15],'pallet base center','Assumed unit load incl. pallet')
        s.ref('Pallet','Base',(0,0,0))
        s.solid((0,0,.65),(.98,.94,1),shade,'Load')
        for x in (-.32,.32):
            s.shape((x,0,.654),(.035,.949,1.005),'teal' if name=='Paper' else 'navy')
        for z in (.46,.84):
            s.shape((0,0,z),(.986,.948,.018),'deck' if name=='Freight' else 'trim')
        s.shape((.494,.08,.67),(.01,.23,.145),'white')
        for y in range(7):
            s.shape((.501,.018+y*.017,.68),(.005,.008,.082),'dark')
        s.write()
    s=asset('Worker',[.45,.56,1.84],'between boots','Standing person, high visibility vest, adjustable limb pivots')
    s.group('Body',rigid=True)
    for side in (-1,1):
        s.group('LegL' if side>0 else 'LegR',(0,.112*side,.89))
        s.shape((0,0,-.394),(.181,.177,.786),'navy',kind='Cylinder',rf=True)
        s.shape((0,0,-.66),(.185,.18,.05),'white',kind='Cylinder')
        s.shape((.038,0,-.812),(.285,.174,.156),'dark',rf=True)
        s.shape((.039,0,-.865),(.294,.177,.05),'tyre')
        s.shape((.13,0,-.783),(.12,.176,.099),'steel',kind='Sphere')
        s.shape((0,side*.085,-.24),(.14,.043,.182),'blue')
        s.end()
        s.group('ArmL' if side>0 else 'ArmR',(0,.206*side,1.4))
        s.shape((.04,0,-.22),(.13,.135,.5),'navy',rot=(0,-9,0),kind='Cylinder',rf=True)
        s.shape((.087,0,-.492),(.14,.125,.17),'dark',kind='Sphere',rf=True)
        s.shape((.068,0,-.38),(.137,.14,.043),'lime',rot=(0,-9,0),kind='Cylinder')
        s.shape((0,0,-.028),(.15,.145,.18),'navy',kind='Sphere',rf=True)
        s.end()
    s.shape((0,0,1.173),(.29,.39,.64),'lime',kind='Cylinder',rf=True)
    for z in (1.02,1.09,1.37):
        s.shape((0,0,z),(.296,.4,.035),'white',kind='Cylinder')
    s.shape((0,0,1.62),(.243,.233,.31),'skin',kind='Sphere',rf=True)
    s.shape((.103,0,1.64),(.067,.226,.069),'dark',kind='Sphere')
    for side in (-1,1):
        s.shape((.132,side*.055,1.646),(.021,.084,.036),'steel',kind='Sphere')
        s.shape((.107,side*.123,1.29),(.027,.034,.38),'white')
        s.shape((.008,side*.118,1.63),(.07,.052,.11),'orange',kind='Sphere')
    s.shape((.117,0,1.597),(.038,.036,.042),'skin',kind='Sphere')
    s.shape((0,0,.919),(.304,.405,.082),'dark',kind='Cylinder')
    s.shape((0,0,1.727),(.285,.27,.21),'amber',kind='Sphere')
    s.shape((.043,0,1.724),(.36,.29,.035),'amber',kind='Cylinder')
    s.shape((0,0,.92),(.45,.56,1.84),'dark','Envelope',hit=True,invisible=True)
    s.group('Tag',(.168,0,1.31))
    s.shape((0,0,0),(.046,.086,.09),'cyan')
    s.end()
    s.end()
    s.write()
    s=asset('Cart',[1.07,.59,1.06],'base center','Picking cart with two trays')
    for x in (-.43,.43):
        for y in (-.245,.245):
            s.shape((x,y,.08),(.16,.16,.07),'tyre',rot=(90,0,0),kind='Cylinder')
            s.solid((x,y,.543),(.034,.034,.78),'steel')
    for z in (.2,.8):
        s.solid((0,0,z),(1,.58,.058),'teal')
        for y in (-.275,.275):
            s.shape((0,y,z+.061),(1,.03,.077),'dark')
    s.solid((-.477,0,.939),(.071,.59,.051),'dark')
    s.write()

def fixtures():
    for name,low in [('Rack',True),('Bridge',False)]:
        s=asset(name,[3.66,1.52,5.64],'ground below bay','Double-sided rack' if low else 'Upper shelves only, ground clearance 2.06 m')
        for side in (-1,1):
            for x in (-1.795,1.795):
                if low:
                    s.solid((x,side*.725,2.82),(.07,.07,5.64),'blue')
                    s.shape((x,side*.725,.16),(.085,.085,.32),'amber')
                    s.shape((x,0,2.7),(.038,1.46,.046),'blue')
                    if side==1:
                        for k in range(4):
                            s.shape((x,0,.78+1.34*k),(.041,1.936,.048),'steel',rot=(43*(-1)**k,0,0))
            for z in ([.09,1.03] if low else [])+[2.15,3.94,5.595]:
                s.solid((0,side*.719,z),(3.52,.08,.09),'orange')
                for x in (-1.21,0,1.21):
                    s.shape((x,side*.762,z),(.22,.005,.056),'white')
        for z in ([.09,1.03] if low else [])+[2.15,3.94]:
            s.solid((0,0,z+.023),(3.52,1.352,.04),'trim')
        if low:
            for x in (-.61,.61):
                s.shape((x,0,.59),(.026,1.33,.89),'blue')
                s.shape((x,0,1.59),(.026,1.33,1.01),'blue')
        s.write()
    for name,hue in [('Inbound','teal'),('Outbound','orange')]:
        s=asset(name,[2.14,.25,3.65],'door center at ground','Assumed open portal, clear width 1.86 m')
        for x in (-1,1):
            s.solid((x,0,1.75),(.14,.25,3.5),'steel')
            for face in (-1,1):
                s.shape((x,face*.132,1.97),(.08,.02,1.38),'dark')
                s.shape((x,face*.15,1.48),(.095,.053,.224),'amber')
                s.shape((x,face*.18,1.51),(.058,.025,.058),'red',rot=(90,0,0),kind='Cylinder')
            for i in range(4):
                s.shape((x,0,.16+.28*i),(.148,.254,.135),'amber')
        s.solid((0,0,3.49),(2.14,.25,.32),hue)
        for face in (-1,1):
            for i in range(3):
                s.shape((0,face*.13,3.21+.04*i),(1.86,.016,.02),'dark')
            for x in (-.68,.68):
                s.shape((x,face*.135,3.49),(.31,.022,.07),'white')
        s.shape((0,0,3.25),(1.86,.195,.15),'trim')
        s.write()
    for n in (1,2,3):
        s=asset('Stack'+str(n),[1,.96,1.15*n],'ground','Static paper stock, merged collision per stack')
        h=1.15*n
        s.solid((0,0,h/2),(1,.96,h),'paper')
        for i in range(n):
            s.shape((0,0,i*1.15+.075),(1.006,.966,.15),'wood')
        for x in (-.31,.31):
            s.shape((x,0,h/2),(.035,.974,h+.002),'teal')
        s.write()

def runs(indices):
    for _,items in itertools.groupby(enumerate(indices), lambda a:a[1]-a[0]):
        t=[v for _,v in items]
        yield t[0],t[-1]

def rectangles(mask):
    # Merge contiguous cells first across rows and then down identical spans.
    spans=collections.defaultdict(list)
    for i,row in enumerate(mask):
        for pair in runs(j for j,q in enumerate(row) if q):
            spans[pair].append(i)
    for (a,b),ys in spans.items():
        for c,d in runs(ys):
            yield a,b,c,d

def inventory(s,g,xy,path):
    stock=json.loads(source(path).read_text('utf-8-sig'))
    units=iter(key for key,n in sorted(stock.items(),key=lambda p:(-p[1],int(p[0]))) for _ in range(n))
    lanes=[]
    for c in range(len(g[0])):
        for top,bottom in runs(i for i,row in enumerate(g) if row[c]==0):
            cells=list(range(top,bottom+1))
            if g[top-1][c]==-1:
                lanes.append((c,cells))
            elif g[bottom+1][c]==-1:
                lanes.append((c,cells[::-1]))
            else:
                mid=len(cells)//2
                lanes.extend([(c,cells[:mid][::-1]),(c,cells[mid:])])
    # Spread the filled lanes over all blocks, with no random state.
    lanes.sort(key=lambda l: ((l[0]*7919+l[1][0]*1429)%65537,l[0]))
    rows=[('load_id','sku','row','col','level','x_m','y_m','base_z_m','placement')]
    stacks=0
    for c,lane in lanes:
        for r in lane:
            x,y=xy(r,c)
            group=list(itertools.islice(units,3))
            if not group:
                break
            stacks+=1
            s.ref('Stack'+str(len(group)),f'Cell_{r}_{c}',(x,y,0),repeat=True)
            for k,key in enumerate(group):
                rows.append((f'P{len(rows):05d}',key,r,c,k+1,x,y,k*1.15,'synthetic'))
    table('A02_inventory',rows)
    return dict(pallets=len(rows)-1,stacks=stacks,skus=len(stock))

def grid(name,step):
    path=next(DATA.glob(name+'_*'))
    with source(path/'1_layout.csv').open(encoding='utf-8-sig') as f:
        g=[list(map(int,r[:-1] if r[-1]=='' else r)) for r in csv.reader(f)]
    h,w=len(g),len(g[0])
    if any(len(row)!=w for row in g):
        raise ValueError('Ragged grid')
    def xy(r,c):
        return round((c+.5)*step,4),round((h-r-.5)*step,4)
    def surface(rect):
        a,b,c,d=rect
        return (*xy((c+d)/2,(a+b)/2),(b-a+1)*step,(d-c+1)*step)
    s=Stage(name,True)
    s.group('Slab')
    for t in rectangles([[k!=-1 for k in row] for row in g]):
        x,y,l,d=surface(t)
        s.shape((x,y,-.1),(l,d,.2),'concrete',hit=True)
    s.end()
    s.group('Markings')
    for code,hue in [(0,'bay'),(-5,'road')]:
        for t in rectangles([[k==code for k in row] for row in g]):
            x,y,l,d=surface(t)
            s.shape((x,y,.001),(l-.015,d-.015,.002),hue)
            if code==0:
                for side in (-1,1):
                    s.shape((x+side*(l/2-.045),y,.003),(.065,d,.002),'white')
                    s.shape((x,y+side*(d/2-.045),.003),(l,.065,.002),'white')
    s.end()
    docks={}
    for k,model,start in [(-3,'Inbound',1),(-4,'Outbound',20 if name=='A03' else 1)]:
        for i,rc in enumerate(((r,c) for r,row in enumerate(g) for c,v in enumerate(row) if v==k),start):
            docks[rc]=(model,i)
    # Perimeter follows occupied-floor edges. Cut clear openings in the boundary.
    s.group('Shell')
    for dr,dc in [(1,0),(-1,0),(0,1),(0,-1)]:
        for i in range(h if dr else w):
            spans=[]
            for j in range(w if dr else h):
                r,c=(i,j) if dr else (j,i)
                nr,nc=r+dr,c+dc
                if g[r][c]==-1 or (0<=nr<h and 0<=nc<w and g[nr][nc]!=-1):
                    continue
                x,y=xy(r,c)
                # Suppress returns on projecting dock cells.
                if (r,c) in docks:
                    continue
                if any(abs(x-xy(a,b)[0])<1.15+step/2 and abs(y-xy(a,b)[1])<1.15+step/2 for a,b in docks):
                    continue
                spans.append(j)
            for a,b in runs(spans):
                x,y=xy(i,(a+b)/2) if dr else xy((a+b)/2,i)
                length=(b-a+1)*step
                size=(length,.14,4.5) if dr else (.14,length,4.5)
                s.solid((x+dc*step/2,y-dr*step/2,2.25),size,'wall')
    s.end()
    s.group('Docks')
    for (r,c),(model,idx) in docks.items():
        x,y=xy(r,c)
        angle=90 if c==0 else 0
        s.ref(model,f'{model}_{idx:02}',(x,y,0),angle,True)
        dock_number(s,idx,x,y,90 if c==0 else 0 if r==0 else 180)
        s.shape((x,y,.004),(step,step,.006),'teal' if model=='Inbound' else 'orange')
    s.end()
    table(name+'_cells',[('row','col','code','x_m','y_m','type','dock_id')]+[
        (r,c,k,*xy(r,c),*docks.get((r,c),({0:'storage',-1:'outside',-2:'aisle',-5:'road'}[k] if k in (0,-1,-2,-5) else '', '')))
        for r,row in enumerate(g) for c,k in enumerate(row)])
    s.group('Inventory')
    extra={}
    if name=='A02':
        extra=inventory(s,g,xy,path/'3_initial_fill_lvl.json')
    else:
        s.ref('Freight','Cargo_1',(*xy(61,31),0))
    s.end()
    if name=='A03':
        s.ref('Forklift','Vehicle_01',(35.75,9.3,0),-90)
        s.ref('Worker','Inspector_01',(30,33.55,0))
        s.camera('DockView',(40,14,5.8),(68,0,155),27)
    else:
        s.ref('Forklift','Vehicle_01',(20,xy(35,10)[1],0))
    s.camera('Plan',(w*step/2,h*step/2,max(w*step,h*step*1.5)),(0,0,0))
    s.write()
    SCENES[name]=dict(rows=h,cols=w,step_m=step,storage=sum(r.count(0) for r in g),
                      inbound=sum(r.count(-3) for r in g),outbound=sum(r.count(-4) for r in g),**extra)

def footwear(tool):
    dwg=source(A05/'Full layout.dwg')
    proc=subprocess.run(['node',str(ROOT/'read_dwg.cjs'),str(tool),str(dwg)],capture_output=True,check=True)
    warning=proc.stderr.decode('utf8',errors='replace').strip()
    if warning:
        print(warning)
    cad=json.loads(proc.stdout)
    if cad['units']!=1:
        raise ValueError('DWG no longer uses inches')
    # Isolate the north-west drawing. Do not superpose four versions of its exterior.
    lines={k:[l for l in v if l[0]<6500 and l[1]>2000] for k,v in cad['lines'].items()}
    shell=lines['A-N-MUR-EXT']+lines['A-E-MUR-EXT']
    origin=[min(min(t[i],t[i+2]) for t in shell) for i in (0,1)]
    def loc(x,y):
        return [round((q-o)*.0254,6) for q,o in zip((x,y),origin)]
    s=Stage('A05',True)
    # A rectangular support slab underneath the footprint includes an apron.
    s.shape((35,40,-.1),(74,84,.2),'concrete','Slab',hit=True)
    s.group('Building')
    counts={}
    for layer,group,height,tint in [('A-N-MUR-EXT','External',6.3,'wall'),('A-E-MUR-EXT','Existing',6.3,'wall'),
                                    ('A-N-MUR-INT','Internal',3.2,'trim'),('A-N-FEN-EXT','Glazing',2.6,'mint')]:
        s.group(group)
        n=0
        for x,y,u,v in lines[layer]:
            length=math.hypot(u-x,v-y)*.0254
            if length<.20:
                continue
            angle=math.degrees(math.atan2(v-y,u-x))
            s.solid((*loc((x+u)/2,(y+v)/2),height/2),(length,.055,height),tint,rot=(0,0,angle))
            n+=1
        s.end()
        counts[group]=n
    s.end()
    beams=[t for t in lines['33 Poutre'] if abs(t[1]-t[3])<.1 and abs(abs(t[0]-t[2])-144.125)<.1]
    xs=sorted(x for x,count in collections.Counter(round((a+c)/2,2) for a,b,c,d in beams).items() if count>20)
    starts=[]
    for y in sorted(set(round(t[1],2) for t in beams)):
        if not starts or y>starts[-1]+65:
            starts.append(y)
    if (len(xs),len(starts))!=(11,16):
        raise ValueError('Inspect changed rack geometry')
    with source(A05/'Storage_Location.csv').open(encoding='utf-8-sig') as f:
        slots=list(csv.DictReader(f))
    source_y=sorted({int(r['y']) for r in slots})
    # WMS centers: six bays west, five east, plus upper-only central stock.
    centers=[102,152,202,252,302,352,450,500,550,600,650]
    xx=dict(zip(centers,xs,strict=True))
    xx[403]=(xs[5]+xs[6])/2
    links=[('originalLocation','source_x','source_y','source_level','bay','slot_x_m','slot_y_m','deck_z_m',
            'stop_x_m','stop_y_m','status')]
    bays={}
    duplicates=collections.Counter((r['x'],r['y'],r['z']) for r in slots)
    for row in slots:
        a,b,k=[int(row[f]) for f in 'xyz']
        face=source_y.index(b)
        side=1 if face%2 else -1
        j=face//2
        col=min(xx,key=lambda q:abs(q-a))
        if abs(a-col)>16:
            raise ValueError('Unrecognized slot')
        x,y=loc(xx[col],starts[j]+30)
        identifier=f'Bay_{j:02}_{col}'
        bays[identifier]=(col,x,y)
        slotx=round(x+(a-col)*1.22/16,5)
        status='estimated_bridge' if col==403 else 'inferred_by_order'
        if duplicates[(row['x'],row['y'],row['z'])]>1:
            status+='|shared_xyz'
        links.append((row['originalLocation'],a,b,k,identifier,slotx,round(y+.38*side,5),
                      [.135,1.075,2.195,3.985][k-1],slotx,round(y+1.46*side,5),status))
    table('A05_locations',links)
    s.group('Shelves')
    for key,(col,x,y) in sorted(bays.items()):
        s.ref('Bridge' if col==403 else 'Rack',key,(x,y,0),repeat=True)
    s.end()
    # Place synthetic actors outside the picking bays.
    x0,y0=loc(xs[0],starts[0]+30)
    s.ref('Worker','Picker',(x0,y0-2.07,0))
    s.ref('Cart','PickingCart',(x0+1.1,y0-2.07,0))
    s.ref('Forklift','Replenishment',(x0+10,y0-3.8,0))
    s.camera('Plan',(35,40,122),(0,0,0))
    s.camera('RackView',(x0-2,y0-7,3.8),(71,0,-23),23)
    s.write()
    SCENES['A05']=dict(cad_origin_in=origin, parser_warning=warning, wall_line_proxies=counts,
                       bays=len(bays),bridges=sum(v[0]==403 for v in bays.values()),locations=len(slots),
                       unique_xyz=len(duplicates), registration='inferred, unverified')

def dock_number(s, idx, x, y, heading):
    # Seven-segment numerals face into the building. The floor markings share their axis.
    a=math.radians(heading)
    def mark(dx,dy,z,sz,shade):
        s.shape((x+dx*math.cos(a)-dy*math.sin(a),y+dx*math.sin(a)+dy*math.cos(a),z),sz,shade,rot=(0,0,heading))
    patterns=('abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg')
    for pos,char in zip((-.084,.084),f'{idx:02}'):
        for part,dx,dz in [('a',0,.104),('b',.052,.052),('c',.052,-.052),('d',0,-.104),
                           ('e',-.052,-.052),('f',-.052,.052),('g',0,0)]:
            if part in patterns[int(char)]:
                mark(pos+dx,-.136,3.49+dz,(.11,.012,.017) if not dx else (.017,.012,.094),'white')
    for dx in (-.78,.78):
        mark(dx,-1.48,.006,(.064,1.72,.002),'amber')

def display():
    s=Stage('Showroom',True)
    s.shape((0,0,-.1),(15,10,.2),'concrete','Floor',hit=True)
    # The showroom is synthetic. Its walls and sample stock do not alter the warehouse maps.
    for i in range(-3,4):
        s.shape((i*2,0,.0003),(.009,10,.0006),'trim')
    for i in range(-2,3):
        s.shape((0,i*2,.0003),(15,.009,.0006),'trim')
    for y in (-3.13,-.48):
        s.shape((-.2,y,.002),(6.7,.078,.002),'amber')
    for i in range(9):
        s.shape((5.62,-3.2+i*.62,.002),(1.55,.286,.002),'white')
    for x in (-6.62,5.02):
        s.shape((x,0,.002),(.08,9.9,.003),'white')
    for x,width in [(-4.03,6.94),(2.25,.38),(6.02,2.96)]:
        s.shape((x,3.51,2.89),(width,.18,5.78),'wall')
    for x in (1,3.5):
        s.shape((x,3.53,2.86),(2.0,.06,5.72),'trim')
        for j in range(12):
            s.shape((x,3.484,.253*j+.16),(1.92,.02,.019),'steel')
        for dx in (-.44,.44):
            s.shape((x+dx,3.46,1.58),(.65,.03,.26),'dark')
            s.shape((x+dx,3.44,1.58),(.59,.022,.21),'blue')
    for x in (-6.96,-.93,4.89,7.34):
        s.shape((x,3.19,2.91),(.2,.28,5.82),'steel')
        s.shape((x,3.19,.47),(.235,.33,.94),'amber')
    for z in (3.91,4.31,5.58):
        s.shape((0,3.32,z),(15,.07,.08),'blue' if z>4 else 'red')
    for x in (-4.42,-3.2,-1.98):
        for h,n in [(.135,2),(1.075,1),(2.195,3),(3.985,2)]:
            if x==-3.2 and h==1.075:
                continue
            for j in range(n):
                z=h+.185+.37*j
                s.shape((x,2.56,z),(.89,.8,.368),'box' if h<2 else 'deck')
                s.shape((x,2.155,z),(.085,.014,.365),'wood')
                s.shape((x+.244,2.15,z+.018),(.206,.015,.122),'white')
                for k in range(6):
                    s.shape((x+.18+.023*k,2.141,z+.018),(.008,.005,.079),'dark')
    dock_number(s,6,1,3.4,0)
    dock_number(s,21,3.5,3.4,0)
    for i,(model,x,y,yaw) in enumerate([('Rack',-3.2,2.64,0),('Inbound',1,3.4,0),('Outbound',3.5,3.4,0),
        ('Paper',-4.4,-.55,0),('Freight',-4.4,-1.9,0),('Forklift',-1.45,-1.8,0),
        ('Pallet',1.53,-1.8,0),('Worker',3.1,-.8,-70),('Cart',4.25,-.8,0)]):
        s.ref(model,model,(x,y,0),yaw)
    s.camera('Overview',(7,-15,9),(63,0,25),34)
    s.write()

def motion():
    """Independent USD timeline illustrating editable pivots. No rigid contact claims."""
    s=Stage('Motion',True)
    s.lines[2:2]=['    startTimeCode = 0','    endTimeCode = 300']
    s.shape((0,0,-.1),(14,9,.2),'concrete','Floor',hit=True)
    s.ref('Rack','Rack',(0,3,0))
    def samples(fn):
        return '{\n'+',\n'.join(f'    {t}: '+vec(fn(t)) for t in range(0,301,5))+'\n}'
    s.put('def Xform "Vehicle" (prepend references = @./library/Forklift.usda@)\n{')
    s.transform((-1,-1.6,0))
    s.put('    over "Chassis"\n    {\n        over "Lift"\n        {')
    s.put('            double3 xformOp:translate.timeSamples = '+samples(
        lambda t:(0,0,.52*(1-math.cos(t*math.pi/150)))))
    s.put('        }\n    }\n}')
    s.put('def Xform "Walker" (prepend references = @./library/Worker.usda@)\n{')
    s.put('    uniform token[] xformOpOrder = ["xformOp:translate"]')
    s.put('    double3 xformOp:translate.timeSamples = '+samples(
        lambda t:(-3+t*.02,.8,.018*(1-math.cos(t*math.pi/15)))))
    s.put('    over "Body"\n    {')
    for name,swing in [('ArmL',16),('ArmR',-16),('LegL',-21),('LegR',21)]:
        s.put(f'        over "{name}"\n        {{')
        s.put('            float3 xformOp:rotateXYZ.timeSamples = '+samples(
            lambda t:(0,swing*math.sin(t*math.pi/30),0)))
        s.put('            uniform token[] xformOpOrder = ["xformOp:translate","xformOp:rotateXYZ"]\n        }')
    s.put('    }\n}')
    s.camera('Overview',(6,-12,6),(68,0,27),32)
    s.write()

def handling():
    """Keyframed insertion, lift, set-down and withdrawal. No force feedback."""
    s=Stage('Handling',True)
    s.lines[2:2]=['    startTimeCode = 0','    endTimeCode = 420']
    s.shape((0,0,-.10),(11,8,.2),'concrete','Floor',hit=True)
    for y in (-.92,.92):
        s.shape((0,y,.002),(9,.065,.003),'amber')
    s.ref('Rack','Storage',(-2,2.67,0))
    s.ref('Worker','Spotter',(2.55,2.0,0),-120)
    s.ref('Cart','Cart',(3.64,2.0,0))
    def ease(t,first,last):
        q=max(0,min(1,(t-first)/(last-first)))
        return q*q*(3-2*q)
    def approach(t):
        return -1.5+1.5*(ease(t,0,120)-ease(t,300,420))
    def height(t):
        return .32*(ease(t,120,190)-ease(t,230,300))
    def translate(fn):
        values=[f'    {i}: '+vec(fn(i)) for i in range(421)]
        s.put('double3 xformOp:translate.timeSamples = {\n'+',\n'.join(values)+'\n}')
        s.put('uniform token[] xformOpOrder = ["xformOp:translate"]')
    s.put('def Xform "Vehicle" (prepend references = @./library/Forklift.usda@)\n{')
    translate(lambda t:(approach(t),0,0))
    s.put('over "Chassis"\n{\n    over "Lift"\n    {')
    translate(lambda t:(0,0,height(t)))
    s.put('    }')
    for axle,radius in [('Drive',.315),('Steer',.253)]:
        for side in ('L','R'):
            s.put('over "'+axle+side+'"\n{')
            angles=[f'{t}: {num(math.degrees((approach(t)+1.5)/radius))}' for t in range(0,421,3)]
            s.put('float xformOp:rotateY.timeSamples = {'+', '.join(angles)+'}')
            s.put('uniform token[] xformOpOrder = ["xformOp:translate","xformOp:rotateY"]\n}')
    s.put('}\n}')
    s.put('def Xform "Cargo" (prepend references = @./library/Freight.usda@)\n{')
    translate(lambda t:(1.69,0,max(0,height(t)-.019)))
    s.put('}')
    s.camera('Overview',(4,-7,3.2),(74,0,27),35)
    s.camera('Side',(1.45,-2.5,.42),(88,0,0),48)
    # Browser uses the same truck and pallet root samples as the authored USD.
    MODEL['Travel']=[[round(approach(i),6),round(height(i),6)] for i in range(421)]
    s.write()

    # The cargo in this variant has no authored motion. Its sole support after
    # lift-off comes from contact with the two independently driven tines.
    p=Stage('Contact',True)
    p.lines[2:2]=['    startTimeCode = 0','    endTimeCode = 420']
    p.put('def PhysicsScene "Physics"\n{\n    vector3f physics:gravityDirection = (0, 0, -1)\n    float physics:gravityMagnitude = 9.81\n}')
    p.shape((0,0,-.1),(11,8,.2),'concrete','Floor',hit=True)
    for y in (-.92,.92):
        p.shape((0,y,.002),(9,.065,.003),'amber')
    p.ref('Rack','Storage',(-2,2.67,0))
    p.ref('Worker','Spotter',(2.55,2.0,0),-120)
    p.ref('Cart','Cart',(3.64,2.0,0))
    p.put('def Xform "Vehicle" (prepend references = @./library/Forklift.usda@)\n{')
    p.put('over "Chassis"\n{')
    values=[f'{i}: {vec((approach(i),0,0))}' for i in range(421)]
    p.put('double3 xformOp:translate.timeSamples = {'+', '.join(values)+'}')
    p.put('over "Lift" (prepend apiSchemas = ["PhysicsRigidBodyAPI"])\n{')
    p.put('bool physics:kinematicEnabled = true')
    values=[f'{i}: {vec((approach(i),0,height(i)))}' for i in range(421)]
    p.put('double3 xformOp:translate.timeSamples = {'+', '.join(values)+'}')
    p.put('uniform token[] xformOpOrder = ["!resetXformStack!", "xformOp:translate"]')
    p.put('}\n}\n}')
    p.put('def Xform "Cargo" (\n    prepend references = @./library/Freight.usda@\n    prepend apiSchemas = ["PhysicsRigidBodyAPI", "PhysicsMassAPI"]\n)\n{')
    p.transform((1.69,0,0))
    p.put('bool physics:kinematicEnabled = false\nfloat physics:mass = 40\n}')
    p.camera('Overview',(4,-7,3.2),(74,0,27),35)
    p.camera('Side',(1.45,-2.5,.42),(88,0,0),48)
    p.write()

def build():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dwg-tool',type=Path,default=PROJECT/'agents/warehouse-tools/libredwg-web')
    parser.add_argument('--grids-only',action='store_true',help='Build shared library and A02/A03 only')
    args=parser.parse_args()
    for folder in (LIB,TABLES):
        folder.mkdir(exist_ok=True)
    vehicle()
    small_assets()
    fixtures()
    display()
    motion()
    handling()
    grid('A03',1.1)
    grid('A02',1.4)
    if not args.grids_only:
        footwear(args.dwg_tool)
    summary=dict(unit='m',axis='Z',vehicle_forward='+X',geometry='proxy',assets=CATALOG,scenes=SCENES,inputs=SOURCES)
    (ROOT/'catalog.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf8')
    print(json.dumps(SCENES,indent=2))
    template=ROOT/'viewer.template.html'
    if template.exists():
        data=json.dumps([PALETTE,MODEL],separators=(',',':'))
        (ROOT/'preview.html').write_text(template.read_text(encoding='utf8').replace('/*DATA*/',data),encoding='utf8')

if __name__=='__main__':
    build()
