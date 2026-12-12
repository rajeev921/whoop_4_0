"""A deterministic peripheral double. No radio, firmware, device secrets or external data."""
from types import SimpleNamespace
import binascii
import math
import struct
import protocol as p

BASE = 1767830400
PROFILES = ('full','standard','motion','v25','unknown','damaged','truncated','silent')
AXES=('ax','ay','az','wx','wy','wz')


def envelope(body):
    """Alternative framing implementation for independent serialization."""
    length=(len(body)+4).to_bytes(2,'little')
    c=int.from_bytes(length,'big')<<8
    for bit in range(23,7,-1):
        if c & (1<<bit):
            c ^= 0x107<<(bit-8)
    return bytes([170])+length+bytes([c])+bytes(body)+binascii.crc32(body).to_bytes(4,'little')


def waveform(i):
    # Synthetic test signal in arbitrary counts, with an artificial 419 samples per second.
    x=2*math.pi*(i/419)*1.2
    return round(150000*math.sin(x)+48000*math.sin(2*x-.6)+14000*math.sin(x/6))


def burst(i,optical=False):
    a=bytearray(1924 if optical else 1920)
    a[:3]=bytes((43,i%256,11 if optical else 10))
    struct.pack_into('<I',a,11,BASE+i)
    if optical:
        for j in range(419):
            k=38+4*j
            a[k:k+3]=waveform(i*419+j).to_bytes(3,'little',signed=True)
            a[k+3]=(i+j)%256
    else:
        struct.pack_into('<BBH',a,17,72,1,833)
        for axis,pos in enumerate((85,285,485,688,888,1088)):
            vals=[]
            for j in range(100):
                t=i+j/100
                wobble=(0.08+0.9*math.sin(t/4)**4)*math.sin(11*t+axis)
                vals.append(round((4096 if axis==2 else 0)+wobble*(1350 if axis<3 else 3500)))
            struct.pack_into('<100h',a,pos,*vals)
    return envelope(a)


def historical(i,v):
    a=bytearray(76 if v==25 else 96)
    a[:3]=bytes((47,v,5))
    struct.pack_into('<II',a,3,i,BASE-3600+i)
    if v==25:
        struct.pack_into('<3h',a,69,0,-8192,14189)
    else:
        # Keep the trailing words constant to exercise uncertainty reporting.
        interval=833+round(17*math.sin(i/2))
        struct.pack_into('<BBH',a,17,round(60000/interval),1,interval)
        struct.pack_into('<HH',a,29,4200+i%51,3100-i%22)
        for k in (36,52):
            struct.pack_into('<fff',a,k,.1*math.sin(i/6),.2,.97)
        a[51]=80+i%6
        struct.pack_into('<8H',a,64,2000+i%31,2400+i%17,1450+i%7,100+i%3,45,54,3073,3074)
    return envelope(a)


def marker(kind):
    return envelope(bytes([49,0,kind])+bytes(10)+struct.pack('<II',77,0)+bytes(3))


class Services:
    def __init__(self,standard):
        self.items={}
        for uuid in ([p.HR,p.BATTERY] if standard else [p.WRITE,*p.NOTIFY,p.HR,p.BATTERY]):
            props=['write'] if uuid==p.WRITE else ['notify']
            if uuid==p.BATTERY:
                props.append('read')
            self.items[uuid]=SimpleNamespace(uuid=uuid,properties=props)

    def get_characteristic(self,c):
        return self.items.get(c)

    def __iter__(self):
        for service,ids in [(p.SERVICE,[p.WRITE,*p.NOTIFY]),('180d',[p.HR]),('180f',[p.BATTERY])]:
            available=[self.items[c] for c in ids if c in self.items]
            if available:
                yield SimpleNamespace(uuid=service,characteristics=available)


class Strap:
    def __init__(self,profile='full',seconds=12,mtu=97):
        if profile not in PROFILES or not 1<=seconds<=300 or not 1<=mtu<=512:
            raise ValueError('Check simulator parameters')
        self.profile,self.seconds,self.mtu=profile,seconds,mtu
        self.services=Services(profile=='standard')
        self.commands=[]
        self.when=BASE
        self.is_connected=False
        self.callbacks={}
        self.pending=[]
        self.step=0
        self.history=False
        self.raw=False
        self.hr=False

    def __call__(self,device,**kwargs):
        return self

    async def __aenter__(self):
        self.is_connected=True
        return self

    async def __aexit__(self,*args):
        self.is_connected=False

    async def start_notify(self,ch,fn):
        self.callbacks[ch.uuid]=fn

    async def read_gatt_char(self,ch):
        assert ch.uuid==p.BATTERY
        return b'\x54'

    async def write_gatt_char(self,ch,data,response):
        if ch.uuid!=p.WRITE or not response or data!=envelope(data[4:-4]) or data[4]!=35:
            raise ValueError('Simulator rejected command')
        seq,cmd=data[5:7]
        arg=data[7:-4]
        self.commands.append((cmd,arg.hex()))
        if cmd==26:
            self.emit(p.RESPONSE,envelope(bytes((36,0,26,seq,0))+struct.pack('<H',837)+bytes(1)))
        elif cmd==35:
            pass
        elif cmd==22:
            self.history=True
        elif cmd==3:
            self.hr=arg==b'\x01'
        elif cmd==63:
            self.raw=arg==b'\x01'
        else:
            raise ValueError('Unsupported simulated command')

    def emit(self,c,data):
        if c not in self.callbacks:
            return
        chunks=[data] if c not in p.NOTIFY else [data[i:i+self.mtu] for i in range(0,len(data),self.mtu)]
        for chunk in chunks:
            self.callbacks[c](self.services.get_characteristic(c),chunk)

    def pump(self):
        i=self.step
        if i>=self.seconds or self.profile=='silent':
            return False
        self.step+=1
        self.when=BASE+i
        if self.history:
            record=historical(i,25 if self.profile=='v25' else 24)
            # Concatenate multiple boundaries in a single notification stream.
            self.emit(p.DATA,(marker(1) if i==0 else b'')+record+
                      (marker(2) if self.step==self.seconds else b''))
            return True
        self.emit(p.HR,struct.pack('<BBH',22,72,853))
        if self.profile=='standard':
            return True
        if i==0:
            self.emit(p.EVENT,envelope(struct.pack('<BBHII',48,1,9,BASE,0)))
        if self.hr:
            self.emit(p.DATA,envelope(struct.pack('<BBIHBBH',40,(254+i)%256,BASE+i,0,72,1,833)+bytes(8)))
        if self.raw:
            self.emit(p.DATA,burst(i))
            if self.profile=='motion':
                return True
            if self.profile=='unknown':
                self.emit(p.DATA,envelope(bytes([43,9,11])+bytes(69)))
                return True
            frame=burst(i,True)
            if self.step==self.seconds:
                if self.profile=='damaged':
                    frame=frame[:-1]+bytes([frame[-1]^1])
                elif self.profile=='truncated':
                    frame=frame[:-40]
            self.emit(p.DATA,frame)
        return True
