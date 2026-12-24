"""Save and restore the active DPI CRTC using the stable libdrm API."""
import ctypes as c
import os
from pathlib import Path


class Mode(c.Structure):
    _fields_ = [('clock', c.c_uint32)] + [(k, c.c_uint16) for k in
        ('hdisplay','hsync_start','hsync_end','htotal','hskew',
         'vdisplay','vsync_start','vsync_end','vtotal','vscan')] + [
        ('vrefresh',c.c_uint32),('flags',c.c_uint32),('type',c.c_uint32),('name',c.c_char*32)]


class Resources(c.Structure):
    _fields_ = [('count_fbs',c.c_int),('fbs',c.POINTER(c.c_uint32)),
        ('count_crtcs',c.c_int),('crtcs',c.POINTER(c.c_uint32)),
        ('count_connectors',c.c_int),('connectors',c.POINTER(c.c_uint32)),
        ('count_encoders',c.c_int),('encoders',c.POINTER(c.c_uint32))] + [
        (k,c.c_uint32) for k in ('min_width','max_width','min_height','max_height')]


class Connector(c.Structure):
    _fields_ = [(k,c.c_uint32) for k in ('connector_id','encoder_id','connector_type','connector_type_id')] + [
        ('connection',c.c_int),('mmWidth',c.c_uint32),('mmHeight',c.c_uint32),
        ('subpixel',c.c_int),('count_modes',c.c_int),('modes',c.POINTER(Mode)),
        ('count_props',c.c_int),('props',c.POINTER(c.c_uint32)),('prop_values',c.POINTER(c.c_uint64)),
        ('count_encoders',c.c_int),('encoders',c.POINTER(c.c_uint32))]


class Encoder(c.Structure):
    _fields_ = [(k,c.c_uint32) for k in ('encoder_id','encoder_type','crtc_id','possible_crtcs','possible_clones')]


class Crtc(c.Structure):
    _fields_ = [(k,c.c_uint32) for k in ('crtc_id','buffer_id','x','y','width','height')] + [
        ('mode_valid',c.c_int),('mode',Mode),('gamma_size',c.c_int)]


class DRM:
    def __init__(self, root, device='/dev/dri/card0'):
        self.device=str(device)
        self.lib=c.CDLL(str(Path(root)/'lib/libdrm.so.2'),use_errno=True)
        self.fd=os.open(self.device,os.O_RDWR|os.O_CLOEXEC)
        for name,kind,args in [('Resources',Resources,[c.c_int]),('Connector',Connector,[c.c_int,c.c_uint32]),
                ('Encoder',Encoder,[c.c_int,c.c_uint32]),('Crtc',Crtc,[c.c_int,c.c_uint32])]:
            fn=getattr(self.lib,'drmModeGet'+name)
            fn.argtypes=args;fn.restype=c.POINTER(kind)
            free=getattr(self.lib,'drmModeFree'+name)
            free.argtypes=[c.POINTER(kind)];free.restype=None
        for name in ('drmSetMaster','drmDropMaster'):
            fn=getattr(self.lib,name);fn.argtypes=[c.c_int];fn.restype=c.c_int
        self.lib.drmModeSetCrtc.argtypes=[c.c_int,c.c_uint32,c.c_uint32,c.c_uint32,c.c_uint32,
            c.POINTER(c.c_uint32),c.c_int,c.POINTER(Mode)]
        self.lib.drmModeSetCrtc.restype=c.c_int

    def checked(self, value, operation):
        if not value:
            code=c.get_errno()
            raise OSError(code,operation+': '+os.strerror(code))
        return value

    def snapshot(self):
        resources=self.checked(self.lib.drmModeGetResources(self.fd),'DRM resources')
        try:
            if not 0<resources.contents.count_connectors<64:
                raise RuntimeError('Unexpected DRM connector count')
            ids=[resources.contents.connectors[i] for i in range(resources.contents.count_connectors)]
        finally:
            self.lib.drmModeFreeResources(resources)
        found=[]
        for number in ids:
            connector=self.checked(self.lib.drmModeGetConnector(self.fd,number),'DRM connector')
            try:
                con=connector.contents
                if con.connection!=1 or con.connector_type==18:  # Writeback is not a physical display.
                    continue
                if (con.connector_type,con.connector_type_id)!=(17,1):
                    raise RuntimeError('Unexpected connected physical DRM output')
                encoder_id=con.encoder_id
            finally:
                self.lib.drmModeFreeConnector(connector)
            if not encoder_id:
                raise RuntimeError('DPI-1 has no active encoder; cannot save stock display')
            encoder=self.checked(self.lib.drmModeGetEncoder(self.fd,encoder_id),'DRM encoder')
            try:
                crtc_id=encoder.contents.crtc_id
            finally:
                self.lib.drmModeFreeEncoder(encoder)
            crtc=self.checked(self.lib.drmModeGetCrtc(self.fd,crtc_id),'DRM CRTC')
            try:
                saved=crtc.contents
                if not saved.mode_valid or not saved.buffer_id or (saved.mode.hdisplay,saved.mode.vdisplay)!=(480,320):
                    raise RuntimeError('Stock DPI CRTC is not an active 480x320 framebuffer')
                found.append({'connector':number,'crtc':saved.crtc_id,'buffer':saved.buffer_id,
                    'x':saved.x,'y':saved.y,'mode_hex':bytes(saved.mode).hex()})
            finally:
                self.lib.drmModeFreeCrtc(crtc)
        if len(found)!=1:
            raise RuntimeError('Expected exactly one active DPI-1 display')
        return {'device':self.device,'outputs':found}

    def restore(self, state):
        if state['device']!=self.device:
            raise RuntimeError('Saved DRM device does not match')
        if self.lib.drmSetMaster(self.fd)!=0:
            code=c.get_errno();raise OSError(code,'Cannot acquire DRM for restoration: '+os.strerror(code))
        try:
            for output in state['outputs']:
                raw=bytes.fromhex(output['mode_hex'])
                if len(raw)!=c.sizeof(Mode):
                    raise RuntimeError('Saved DRM mode is incomplete')
                mode=Mode.from_buffer_copy(raw)
                if (mode.hdisplay,mode.vdisplay)!=(480,320):
                    raise RuntimeError('Saved DRM mode is not 480x320')
                connectors=(c.c_uint32*1)(output['connector'])
                result=self.lib.drmModeSetCrtc(self.fd,output['crtc'],output['buffer'],
                    output['x'],output['y'],connectors,1,c.byref(mode))
                if result!=0:
                    code=c.get_errno();raise OSError(code,'Restore stock DPI CRTC: '+os.strerror(code))
        finally:
            self.lib.drmDropMaster(self.fd)

    def close(self):
        if self.fd is not None:
            os.close(self.fd);self.fd=None

    def __enter__(self):return self
    def __exit__(self,*_):self.close()
