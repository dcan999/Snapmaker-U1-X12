# U1-X12 explicit startup recovery, before optional USB discovery.
# SPDX-License-Identifier: GPL-3.0-or-later
import errno
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import termios
import tty


VERSION = "u1x12-startup-v5"
WORKER_TIMEOUT = 45.
USB_DEVICES = Path("/sys/bus/usb/devices")
USB_CONTROLLER = Path("/sys/devices/platform/fed00000.usb")
SERIAL_PREFIX = "/dev/serial/by-path/platform-fed00000.usb-usb-0:"
HUB_PORTS = tuple("1.3.%d" % port for port in range(1, 5))
PORTS = {4: 3, 5: 4, 6: 2, 7: 1}
AHUB_CONSTANTS = {
    "AHUB_BENCH_REV": 1, "AHUB_POWER_GPIO": 2,
    "AHUB_BOOT1_GPIO": 6, "AHUB_BOOT2_GPIO": 7,
    "AHUB_BOOT3_GPIO": 0, "AHUB_BOOT4_GPIO": 1,
    "AHUB_BOOT_DELAY_MS": 200, "AHUB_CONNECT_TIMEOUT_MS": 120000,
    "AHUB_HOST_TIMEOUT_MS": 5000,
}


def valid_controller_name(name):
    # Keep the existing pin namespaces; stock/tool MCUs cannot be made
    # optional through this controller-only mechanism.
    return (isinstance(name, str)
            and (name in ('ahub', 'pitb') or bool(re.fullmatch(
                r'[A-Za-z][A-Za-z0-9_]*2', name)))
            and not re.fullmatch(r'(?i)(?:e|aux|mcu|host)\d*', name))


def head_serials(hub_port, indices):
    return {index: "%s%s.%d:1.0" % (SERIAL_PREFIX, hub_port, PORTS[index])
            for index in indices}


def valid_hub_port(port):
    # At most five non-root hub tiers; the final head adds one device tier.
    return (isinstance(port, str) and len(port) <= 32
            and re.fullmatch(r"[1-9][0-9]*(?:\.[1-9][0-9]*){0,4}", port) is not None
            and all(int(value) <= 255 for value in port.split(".")))


def validate_request(request):
    if request.get("hub_port") is not None and not valid_hub_port(request["hub_port"]):
        raise ValueError("Unexpected primary auxiliary USB hub port")
    if type(request.get("skip_tools", False)) is not bool:
        raise ValueError("skip_tools must be a boolean")
    ahub = request.get("ahub_serial", "")
    if not re.fullmatch(r"/dev/serial/by-id/usb-Klipper_rp2040-U1DD-AHUB-bench1_[0-9A-Fa-f]+-if00", ahub):
        raise ValueError("Unexpected AHUB USB identity: " + str(ahub))
    tools = request.get("serials", {})
    if not tools or any(str(i) not in ("4", "5", "6", "7") for i in tools):
        raise ValueError("Expected configured auxiliary tools T4-T7")
    serials = {int(index): path for index, path in tools.items()}
    configured_ports = set()
    for index,path in serials.items():
        suffix = '.%d:1.0' % PORTS[index]
        if not isinstance(path,str) or not path.startswith(SERIAL_PREFIX) or not path.endswith(suffix):
            raise ValueError('Auxiliary serial paths must keep their configured T4-T7 head sockets')
        port = path[len(SERIAL_PREFIX):-len(suffix)]
        if not valid_hub_port(port):
            raise ValueError('Invalid auxiliary USB hub path')
        configured_ports.add(port)
    if len(configured_ports) != 1:
        raise ValueError("Auxiliary serial paths must share a hub and keep the configured T4-T7 head sockets")
    return serials


def hub_identity(device):
    return tuple((device / key).read_text().strip().lower()
                 for key in ("bDeviceClass", "idVendor", "idProduct"))


def find_aux_hubs(devices=USB_DEVICES, controller=USB_CONTROLLER, recursive=False):
    controller = controller.resolve(strict=True)
    hubs = []
    for entry in devices.glob("*-*" if recursive else "*-1.3.[1-4]"):
        try:
            device = entry.resolve(strict=True)
            if controller not in device.parents:
                continue
            if not recursive and hub_identity(device.parent) != ("09", "05e3", "0610"):
                continue
            if hub_identity(device) != ("09", "1a86", "8091"):
                continue
            port = (device / "devpath").read_text().strip()
            if not valid_hub_port(port) or (not recursive and port not in HUB_PORTS):
                continue
            hubs.append((port, device.name, (device / "devnum").read_text().strip()))
        except FileNotFoundError:
            # A USB device can disappear while its sysfs entries are being read.
            continue
    return sorted(hubs)


def find_aux_hub(devices=USB_DEVICES, controller=USB_CONTROLLER, hub_port=None):
    hubs = find_aux_hubs(devices, controller, recursive=hub_port is not None)
    if hub_port is not None:
        if not valid_hub_port(hub_port):
            raise ValueError("Unexpected primary auxiliary USB hub port")
        hubs = [hub for hub in hubs if hub[0] == hub_port]
    if len(hubs) > 1:
        raise RuntimeError("Multiple matching auxiliary USB hubs; cannot select a tool bank")
    return hubs[0] if hubs else None


def require_character_device(path):
    try:
        values = os.stat(path)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise
    if not stat.S_ISCHR(values.st_mode):
        raise RuntimeError("USB path is not a character device: " + path)
    return True


class NativeSession:
    """Use the installed Klipper transport, without starting ClockSync."""
    def __init__(self, reactor):
        import serialhdl
        self.reactor = reactor
        self.reader = serialhdl.SerialReader(reactor, "U1X8 preflight: ")

    def connect(self, path):
        # CDC only; do not toggle baud/DTR or invoke a ROM bootloader.
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, termios.TIOCEXCL)
            tty.setraw(fd, termios.TCSANOW)
            stream = os.fdopen(fd, "rb+", 0)
        except BaseException:
            os.close(fd)
            raise
        try:
            if not self.reader._start_session(stream):
                raise RuntimeError("No Klipper dictionary from " + path)
        except BaseException:
            self.reader.disconnect()
            stream.close()
            raise

    def identity(self, role):
        parser = self.reader.get_msgparser()
        model = parser.get_constant("MCU")
        if role == "ahub":
            if model != "rp2040":
                raise RuntimeError("AHUB is not an RP2040: " + str(model))
            for name, value in AHUB_CONSTANTS.items():
                if parser.get_constant_int(name, None) != value:
                    raise RuntimeError("AHUB firmware constant mismatch: " + name)
        elif role == "rp2040":
            if model != "rp2040":
                raise RuntimeError("Expansion controller is not an RP2040: " + str(model))
        # The pinned AT32F415 build advertises the STM32 compatibility name.
        elif model not in ("stm32f105xc", "at32f415"):
            raise RuntimeError("Unexpected auxiliary MCU model: " + str(model))
        elif parser.get_constant_int("AHUB_BENCH_REV", None) is not None:
            raise RuntimeError("An AHUB controller is connected to an auxiliary tool port")
        self.frequency = parser.get_constant_float("CLOCK_FREQ")
        if not 0. < self.frequency < 1.e9:
            raise RuntimeError("Invalid MCU clock frequency")
        version, build = parser.get_version_info()
        return {"model": model, "version": version}

    def query(self, command, response):
        return self.reader.send_with_response(command, response)

    def send(self, command):
        self.reader.send(command)

    def close(self):
        stream = self.reader.serial_dev
        if stream is not None:
            try:
                fcntl.ioctl(stream.fileno(), termios.TIOCNXCL)
            except OSError:
                pass
        self.reader.disconnect()


def wait_for_device(reactor, path, present, seconds=5.):
    deadline = reactor.monotonic() + seconds
    while not present(path):
        now = reactor.monotonic()
        if now >= deadline:
            raise RuntimeError("USB device did not return: " + path)
        reactor.pause(min(deadline, now + .05))


def uptime(session):
    value = session.query("get_uptime", "uptime")
    return ((int(value["high"]) << 32) | int(value["clock"])) / session.frequency


def recover_device(reactor, path, role, present, factory=NativeSession):
    session = factory(reactor)
    trusted = False
    try:
        wait_for_device(reactor, path, present)
        session.connect(path)
        identity = session.identity(role)
        trusted = True
        before_config = session.query("get_config", "config")
        before_uptime = uptime(session)
        # An age of at least one second makes an ignored reset observable,
        # even if both the old and new MCU are otherwise unconfigured.
        if before_uptime < 1.:
            reactor.pause(reactor.monotonic() + 1. - before_uptime)
            before_uptime = uptime(session)
        before_time = reactor.monotonic()
        logging.info("U1X8 startup: reset %s (%s), configured=%s shutdown=%s",
                     role, identity["model"], before_config["is_config"], before_config["is_shutdown"])
        session.send("reset")
        reactor.pause(reactor.monotonic() + .25)
        session.close()
        trusted = False
        reactor.pause(reactor.monotonic() + .50)
        wait_for_device(reactor, path, present)
        session = factory(reactor)
        session.connect(path)
        after_identity = session.identity(role)
        trusted = True
        if identity != after_identity:
            raise RuntimeError("MCU identity changed during reset: " + role)
        after = session.query("get_config", "config")
        after_uptime = uptime(session)
        elapsed = reactor.monotonic() - before_time
        if after["is_shutdown"] or after["is_config"]:
            raise RuntimeError("MCU did not return to fresh, unconfigured state: " + role)
        if after_uptime >= before_uptime + elapsed - .30:
            raise RuntimeError("MCU uptime did not reset: " + role)
        return {**identity, "reset_verified": True,
                "was_configured": bool(before_config["is_config"]),
                "was_shutdown": bool(before_config["is_shutdown"])}
    except BaseException:
        if trusted:
            try:
                session.send("emergency_stop")
                reactor.pause(reactor.monotonic() + .10)
            except Exception:
                pass
        raise
    finally:
        session.close()


def discover(reactor, indices, present, seconds=4., max_seconds=8., quiet_seconds=1.,
             find_hub=find_aux_hub):
    # The intentional bank reset can leave old USB nodes briefly visible.
    # Do not mistake their delayed removal for a fault before re-enumeration
    # has settled. Every observed port must return; never prune a lost head.
    started = reactor.monotonic()
    minimum = started + seconds
    deadline = started + max_seconds
    seen, previous = set(), None
    seen_port, previous_hub = None, None
    last_change = started
    while True:
        now = reactor.monotonic()
        hub = find_hub()
        if hub is not None:
            if seen_port is not None and hub[0] != seen_port:
                raise RuntimeError("Auxiliary USB hub moved during startup")
            seen_port = hub[0]
        serials = head_serials(hub[0], indices) if hub is not None else {}
        current = {index for index, path in serials.items() if present(path)}
        if hub != previous_hub or current != previous:
            logging.info("U1X8 startup USB settle +%.3fs: hub=%s present=%s added=%s removed=%s",
                         now - started, hub, sorted(current), sorted(current - (previous or set())),
                         sorted((previous or set()) - current))
            previous = current
            previous_hub = hub
            last_change = now
        seen.update(current)
        lost = seen - current
        hub_lost = seen_port is not None and hub is None
        if now >= minimum and now - last_change >= quiet_seconds and not lost and not hub_lost:
            logging.info("U1X8 startup USB stable after %.3fs: present=%s", now - started, sorted(current))
            return hub, serials, sorted(current)
        if now >= deadline:
            if hub_lost:
                raise RuntimeError("Auxiliary USB hub disappeared during startup and did not return")
            if lost:
                raise RuntimeError("Auxiliary USB device disappeared during startup and did not return: "
                                   + str(sorted(lost)))
            raise RuntimeError("Auxiliary USB enumeration did not become stable during startup")
        reactor.pause(min(deadline, now + .05))


def recover_bank(reactor, request, present=require_character_device, factory=NativeSession,
                 find_hub=None):
    configured = validate_request(request)
    started = reactor.monotonic()
    ahub = recover_device(reactor, request["ahub_serial"], "ahub", present, factory)
    if find_hub is None:
        find_hub = lambda: find_aux_hub(hub_port=request.get("hub_port"))
    # Do not send get_clock here: that would arm AHUB's five-second host
    # timeout before the normal MCU objects can maintain their clock streams.
    try:
        if request.get("skip_tools", False):
            hub, serials, selected = None, {}, []
        else:
            hub, serials, selected = discover(reactor, configured, present, find_hub=find_hub)
        if hub is not None and request.get("hub_port") is not None and hub[0] != request["hub_port"]:
            raise RuntimeError("Discovered AUX hub differs from the explicit primary binding")
        tools = {}
        for index in selected:
            if find_hub() != hub:
                raise RuntimeError("Auxiliary USB hub changed after discovery")
            tools[index] = recover_device(reactor, serials[index], "T%d" % index, present, factory)
        if not request.get("skip_tools", False) and find_hub() != hub:
            raise RuntimeError("Auxiliary USB hub changed after discovery")
        for index in selected:
            if not present(serials[index]):
                raise RuntimeError("T%d disappeared after reset" % index)
    except BaseException:
        cutoff = factory(reactor)
        try:
            cutoff.connect(request["ahub_serial"])
            cutoff.identity("ahub")
            cutoff.send("emergency_stop")
            reactor.pause(reactor.monotonic() + .10)
        except Exception:
            logging.exception("U1X8 startup: could not confirm emergency cutoff")
        finally:
            cutoff.close()
        raise
    return {"version": VERSION, "ok": True, "ahub": ahub, "tools": tools,
            "hub_port": hub[0] if hub is not None else None,
            "serials": {str(index): path for index, path in serials.items()},
            "present_tools": selected, "missing_tools": sorted(set(configured) - set(selected)),
            "elapsed": round(reactor.monotonic() - started, 3)}


def prepare(printer, config, serials, hub_port=None, skip_tools=False):
    if not config.has_section("mcu ahub"):
        raise config.error("U1X8 startup recovery requires [mcu ahub]")
    ahub = config.getsection("mcu ahub")
    serial = ahub.get("serial", note_valid=False)
    if ahub.get("restart_method", "command", note_valid=False) != "command":
        raise config.error("U1X8 AHUB restart_method must be command")
    request = {"ahub_serial": serial, "serials": {str(i): path for i, path in serials.items()},
               "parent_pid": os.getpid()}
    if hub_port is not None:
        request["hub_port"] = hub_port
    if skip_tools:
        request["skip_tools"] = True
    try:
        validate_request(request)
    except ValueError as error:
        raise config.error(str(error))
    if printer.lookup_objects("mcu"):
        raise config.error("U1X8 recovery must run before MCU objects are created")
    if printer.get_start_args().get("debugoutput"):
        raise config.error("U1X8 hardware startup recovery is unavailable in file-output mode")
    command = [sys.executable, str(Path(__file__).resolve()), "--worker"]
    logging.info("U1X8 startup: begin bounded AHUB/auxiliary recovery before USB discovery")
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    try:
        output, errors = process.communicate(json.dumps(request), timeout=WORKER_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        output, errors = process.communicate()
        if errors:
            logging.error("U1X8 startup worker timed out; last progress: %s", errors[-16000:])
        raise config.error("U1X8 startup recovery timed out; printer remains stopped. Check AHUB/auxiliary USB and power.")
    except BaseException:
        process.kill()
        process.communicate()
        raise
    if errors:
        logging.info("U1X8 startup worker: %s", errors[-16000:])
    try:
        report = json.loads(output)
    except (ValueError, TypeError):
        raise config.error("U1X8 startup recovery returned no valid result; printer remains stopped")
    if process.returncode or report.get("ok") is not True:
        raise config.error("U1X8 startup recovery failed: " + str(report.get("error", "worker failure")))
    present_tools = report.get("present_tools", [])
    discovered_port = report.get("hub_port")
    expected = head_serials(discovered_port, serials) if valid_hub_port(discovered_port) else {}
    if (len(present_tools) != len(set(present_tools)) or not set(present_tools).issubset(serials)
            or report.get("missing_tools") != sorted(set(serials) - set(present_tools))
            or report.get("serials") != {str(index): path for index, path in expected.items()}
            or (not valid_hub_port(discovered_port) and (discovered_port is not None or present_tools))
            or (hub_port is not None and discovered_port is not None and discovered_port != hub_port)
            or (skip_tools and (discovered_port is not None or present_tools))):
        raise config.error("U1X8 startup recovery returned inconsistent tool inventory")
    logging.info("U1X8 startup: verified fresh AHUB/auxiliary firmware; hub=%s present=%s missing=%s elapsed=%.3fs",
                 discovered_port, present_tools, report["missing_tools"], report["elapsed"])
    return report


def recover_controllers(reactor, request, present=require_character_device, factory=NativeSession):
    controllers = request.get('controllers')
    if not isinstance(controllers,dict) or not controllers or len(controllers)>4:
        raise ValueError('Expected one to four explicitly selected expansion controllers')
    serials = set()
    for name,item in controllers.items():
        if (not valid_controller_name(name)
                or not isinstance(item,dict) or item.get('role') not in ('ahub','rp2040')
                or not re.fullmatch(r'/dev/serial/by-id/[A-Za-z0-9_.:+-]+',item.get('serial',''))):
            raise ValueError('Invalid expansion controller request')
        if item['serial'] in serials:
            raise ValueError('Duplicate expansion controller USB identity')
        serials.add(item['serial'])
    result = {}
    for name,item in sorted(controllers.items()):
        result[name] = recover_device(reactor,item['serial'],item['role'],present,factory)
    return {'ok':True,'version':VERSION,'controllers':result}


def prepare_controllers(printer, controllers):
    if not controllers:
        return {'ok':True,'version':VERSION,'controllers':{}}
    if printer.lookup_objects('mcu') or printer.get_start_args().get('debugoutput'):
        raise printer.config_error('Expansion recovery requires a real pre-MCU startup')
    request = {'mode':'controllers','controllers':controllers,'parent_pid':os.getpid()}
    process = subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker'],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        output,errors = process.communicate(json.dumps(request),timeout=WORKER_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise printer.config_error('Expansion controller recovery timed out; inspect USB and firmware')
    except BaseException:
        process.kill()
        process.communicate()
        raise
    if errors:
        logging.info('U1-X12 expansion recovery: %s',errors[-16000:])
    try:
        report = json.loads(output)
    except (ValueError,TypeError):
        raise printer.config_error('Expansion recovery returned an invalid report')
    if (process.returncode or report.get('ok') is not True
            or set(report.get('controllers',{})) != set(controllers)
            or any(value.get('reset_verified') is not True for value in report['controllers'].values())):
        raise printer.config_error('Expansion controller recovery failed; inspect USB and firmware')
    return report


def worker_main():
    # The parent imposes a hard process deadline on the native transport's
    # retry waits. All USB descriptors close when this short worker exits.
    import ctypes
    import signal
    # A stopped/killed host must not leave an orphan resetting devices.
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0):
        raise RuntimeError("Cannot attach startup worker lifetime to the Klipper process")
    request = json.load(sys.stdin)
    if os.getppid() != request.get("parent_pid"):
        raise RuntimeError("Klipper parent exited before startup recovery")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import reactor
    loop = reactor.Reactor()
    result = {}

    def run(eventtime):
        try:
            if request.get('mode') == 'controllers':
                result.update(recover_controllers(loop,request))
            else:
                result.update(recover_bank(loop, request))
        except Exception as error:
            logging.exception("U1X8 startup recovery failed")
            result.update(ok=False, error=str(error))
        finally:
            loop.end()

    loop.register_callback(run)
    try:
        loop.run()
    finally:
        loop.finalize()
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        raise SystemExit("Internal U1X8 startup worker; use the update installer to stage this module.")
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(worker_main())
