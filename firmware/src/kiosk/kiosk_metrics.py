"""Sample the complete trial process set. CPU 100% means one CPU core."""
import collections,os,re,threading,time
from pathlib import Path
from kiosk_common import memory_kib
from kiosk_hardware import identity


def sample(groups, explicit):
    records=[]
    for directory in Path('/proc').glob('[0-9]*'):
        try:
            fields=(directory/'stat').read_text().rsplit(')',1)[1].split()
            pid=int(directory.name)
            if fields[0]=='Z' or (int(fields[2]) not in groups and pid not in explicit):continue
            status=(directory/'status').read_text()
            rss=re.search(r'^VmRSS:\s+(\d+)',status,re.MULTILINE)
            pss=None
            try:
                values=(directory/'smaps_rollup').read_text()
                match=re.search(r'^Pss:\s+(\d+)',values,re.MULTILINE)
                if match:pss=int(match.group(1))
            except OSError:pass
            records.append({'pid':pid,'start':fields[19],'ticks':int(fields[11])+int(fields[12]),
                'rss_kib':int(rss.group(1)) if rss else 0,'pss_kib':pss})
        except (OSError,ValueError,IndexError):pass
    return records


class Monitor:
    def __init__(self,guard,max_samples=None,interval=1):
        self.guard=guard;self.samples=collections.deque(maxlen=max_samples) if max_samples else []
        self.interval=interval;self.total_samples=0;self.peak_pss=None;self.minimum_available=None
        self.peak_cpu=None;self.maximum_processes=0;self.visible_seconds=0;self.weighted_cpu=0
        self.stop=threading.Event();self.phase='startup'
        self.thread=threading.Thread(target=self.run,daemon=True)
        self.thread.start()

    def run(self):
        previous={};last=None;hz=os.sysconf('SC_CLK_TCK')
        while not self.stop.is_set():
            now=time.monotonic()
            groups={x['identity']['pid'] for x in list(self.guard.state['jobs'])}
            explicit={os.getpid(),self.guard.proc.pid}
            records=sample(groups,explicit)
            delta=0
            current={}
            for process in records:
                key=(process['pid'],process['start']);ticks=process['ticks']
                if key in previous:delta+=max(0,ticks-previous[key])
                current[key]=ticks
            previous=current
            elapsed=now-last if last is not None else None
            entry={'monotonic':now,'phase':self.phase,
                'pss_kib':sum(p['pss_kib'] for p in records) if records and all(p['pss_kib'] is not None for p in records) else None,
                'rss_sum_kib':sum(p['rss_kib'] for p in records),
                'process_count':len(records),'system_available_kib':memory_kib().get('MemAvailable',0),
                'cpu_one_core_percent':round(delta/hz/elapsed*100,2) if elapsed else None,
                'interval_seconds':elapsed}
            self.samples.append(entry);self.total_samples+=1
            if entry['pss_kib'] is not None:
                self.peak_pss=entry['pss_kib'] if self.peak_pss is None else max(self.peak_pss,entry['pss_kib'])
            available=entry['system_available_kib']
            self.minimum_available=available if self.minimum_available is None else min(self.minimum_available,available)
            self.maximum_processes=max(self.maximum_processes,entry['process_count'])
            if entry['phase']=='visible' and entry['cpu_one_core_percent'] is not None:
                cpu=entry['cpu_one_core_percent'];self.visible_seconds+=elapsed
                self.weighted_cpu+=cpu*elapsed
                self.peak_cpu=cpu if self.peak_cpu is None else max(self.peak_cpu,cpu)
            last=now;self.stop.wait(self.interval)

    def finish(self):
        self.stop.set();self.thread.join(timeout=3)
        return {'peak_ui_pss_kib':self.peak_pss,
            'min_system_available_kib':self.minimum_available,
            'mean_visible_cpu_one_core_percent':round(self.weighted_cpu/self.visible_seconds,2) if self.visible_seconds else None,
            'peak_visible_cpu_one_core_percent':self.peak_cpu,
            'max_process_count':self.maximum_processes,'sample_count':self.total_samples,
            'retained_samples':len(self.samples),'sample_interval_seconds':self.interval,
            'note':'Includes Chromium, Cage, seatd, renderer launcher and watchdog. Controller is separate. CPU 100% is one core; not printing validation. RSS sums double-count shared pages. Detailed samples are bounded in managed sessions; summary covers all samples.'}
