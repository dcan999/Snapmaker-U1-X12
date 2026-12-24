"""Passive stock-screen return gesture, hold-threshold v0.2.5.

Bottom-center can use a 130px (~20mm) square and fires while still held.
Other regions retain release activation. No maximum contact duration applies.
Stock input is neither grabbed nor injected. Open the stock nozzle-temperature
dropdown before using bottom-center so its backdrop blocks underlying buttons.
"""
import json
import math
import os
from pathlib import Path
import tempfile
import time


class ReturnGesture:
    def __init__(self, corner='top-left', size=24, seconds=8.0, motion=10.0):
        if corner not in ('top-left','top-center','bottom-left','bottom-center','bottom-right'):
            raise ValueError('Choose a return region other than Snapmaker top-right')
        maximum_size = 130 if corner == 'bottom-center' else 96 if corner == 'top-center' else 48
        if not 8 <= size <= maximum_size or not 3 <= seconds <= 15 or not 1 <= motion <= size:
            raise ValueError('Unexpected return gesture configuration')
        self.corner,self.size,self.seconds,self.motion=corner,size,seconds,motion
        self.release_to_activate = corner != 'bottom-center'
        self.last_record=None
        self.reset()

    def reset(self):
        self.started=None;self.origin=None;self.contact=None

    def bounds(self):
        if self.corner in ('top-center','bottom-center'):
            left=(480-self.size)//2
            top=0 if self.corner=='top-center' else 320-self.size
            return [left,top,left+self.size,top+self.size]
        if self.corner=='top-left':return [0,0,self.size,self.size]
        if self.corner=='bottom-left':return [0,320-self.size,self.size,320]
        return [480-self.size,320-self.size,480,320]

    def inside(self,x,y):
        left,top,right,bottom=self.bounds()
        return left<=x<right and top<=y<bottom

    def record(self, now, accepted, reason, trigger, release=None):
        contact = self.contact
        self.last_record={'revision':'hold-threshold-v0.2.5','recorded_unix_seconds':round(time.time(),3),
            'region':self.corner,'bounds_xyxy_exclusive':self.bounds(),
            'start_xy':contact['origin'],'last_xy':contact['last'],'release_xy':release,
            'duration_seconds':round(max(0,now-contact['time']),3),'required_seconds':self.seconds,
            'max_motion_pixels':round(contact['max_motion'],2),'allowed_motion_pixels':self.motion,
            'accepted':accepted,'reason':reason,'trigger':trigger}

    def check_hold(self, now=None):
        now=time.monotonic() if now is None else now
        contact=self.contact
        if (self.release_to_activate or contact is None or contact['fired']
                or contact['cancel'] is not None or now-contact['time']<self.seconds):
            return False
        contact['fired']=True
        self.started=None
        self.record(now,True,'accepted','hold')
        return True

    def cancel(self, reason, now=None):
        now=time.monotonic() if now is None else now
        recorded=self.contact is not None and not self.contact['fired']
        if recorded:self.record(now,False,reason,'cancel')
        self.reset()
        return recorded

    def feed(self,event,now=None):
        now=time.monotonic() if now is None else now
        kind,x,y=event['type'],event['x'],event['y']
        if kind=='mousePressed':
            self.reset()
            valid=self.inside(x,y)
            self.contact={'time':now,'origin':[x,y],'last':[x,y],'max_motion':0,'fired':False,
                'cancel':None if valid else 'outside_start_region'}
            if valid:self.started,self.origin=now,(x,y)
            return False
        if self.contact is None:return False
        contact=self.contact
        if contact['fired']:
            if kind=='mouseReleased':self.reset()
            return False
        contact['last']=[x,y]
        distance=math.hypot(x-contact['origin'][0],y-contact['origin'][1])
        contact['max_motion']=max(contact['max_motion'],distance)
        if contact['cancel'] is None:
            if not self.inside(x,y):contact['cancel']='left_region'
            elif distance>self.motion:contact['cancel']='moved_too_far'
        if contact['cancel'] is not None:self.started=None
        if kind=='mouseReleased':
            duration=max(0,now-contact['time'])
            reason=contact['cancel']
            if reason is None and duration<self.seconds:reason='hold_too_short'
            accepted=reason is None
            # A release processed at the deadline remains a valid fallback if
            # the timer has not fired yet. Release is no longer required.
            trigger='release' if self.release_to_activate else 'release-fallback'
            self.record(now,accepted,'accepted' if accepted else reason,trigger,[x,y])
            self.reset()
            return accepted
        return False


class StockTouchMonitor:
    def __init__(self,touch,gesture,diagnostic_path=None):
        self.touch,self.gesture=touch,gesture
        self.contacts=set();self.slot=0
        self.quiet=True
        self.diagnostic_path=Path(diagnostic_path) if diagnostic_path is not None else Path(__file__).resolve().parent/'switcher-state/last-gesture.json'

    def record(self):
        value=self.gesture.last_record
        if not value or (value['duration_seconds']<1 and value['reason']=='outside_start_region'):
            return
        path=self.diagnostic_path
        if not path.parent.is_dir():return
        temporary=None
        try:
            fd,temporary=tempfile.mkstemp(prefix='.gesture-',dir=path.parent)
            with os.fdopen(fd,'w') as stream:
                json.dump(value,stream,indent=2);stream.write('\n');stream.flush();os.fsync(stream.fileno())
            os.replace(temporary,path)
        except OSError:
            pass  # Diagnostic I/O must not prevent a display handoff.
        finally:
            if temporary and os.path.exists(temporary):
                try:os.unlink(temporary)
                except OSError:pass

    def poll(self):
        import select
        while select.select([self.touch.fd],[],[],0)[0]:
            data=os.read(self.touch.fd,self.touch.EVENT.size*64)
            if not data:raise RuntimeError('Stock touchscreen input closed')
            for _,_,kind,code,value in self.touch.EVENT.iter_unpack(data):
                if kind==0 and code==3:
                    if self.gesture.cancel('input_dropped'):self.record()
                    self.quiet=True
                    raise RuntimeError('Stock touch input queue overran')
                if kind==3:
                    if code==0x2f:self.slot=value
                    elif code==0x39:
                        if value>=0:self.contacts.add(self.slot)
                        else:self.contacts.discard(self.slot)
                event=self.touch.parser.feed(kind,code,value)
                if len(self.contacts)>1:
                    if self.gesture.cancel('multiple_contacts'):self.record()
                    self.quiet=True
                if event:
                    if self.quiet:
                        if event['type']=='mousePressed' and len(self.contacts)<=1:self.quiet=False
                        else:continue
                    accepted=self.gesture.feed(event)
                    if event['type']=='mouseReleased':self.record()
                    if accepted:return True
        # TouchParser emits nothing for a stationary finger: poll the clock
        # only after draining releases/motion/multitouch from the input queue.
        if not self.quiet and self.gesture.check_hold():
            self.record()
            return True
        return False

    def close(self):self.touch.close()
