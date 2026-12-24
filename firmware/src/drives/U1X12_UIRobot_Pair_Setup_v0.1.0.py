#!/usr/bin/env python3
"""Check the two U1-X12 bench drives and assign the isolated second drive to node 6."""

import argparse
import fcntl
import importlib.util
from pathlib import Path
import socket
import subprocess


FIRST_NODE = 5
SECOND_NODE = 6
BENCH_SCRIPT = 'U1X12_UIRobot_Swap_Bench_Test_v0.1.0.py'


class SetupError(RuntimeError):
    pass


def load_bench():
    path = Path(__file__).resolve().with_name(BENCH_SCRIPT)
    spec = importlib.util.spec_from_file_location('uirobot_swap_bench', path)
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    return bench


def select_node(bench, node):
    # SimpleCAN3 addresses for nodes 5 and 6 with host ID 4.
    bench.REQUEST_BASE = 0x84000080 | (node << 19)
    bench.REPLY_BASE = 0x80000000 | (node << 24)


def read_serial(bench, bus):
    serial = int.from_bytes(bench.exchange(bus, 0x0C, (4,)), 'little')
    if serial in (0, 0xFFFFFFFF):
        raise SetupError(f'Invalid drive serial {serial}')
    return serial


def protocol_parameter(bench, bus, index):
    key = bytes([index])
    return bench.exchange(bus, 0x01, (2,), key, prefix=key)[1]


def read_address(bench, bus, node):
    select_node(bench, node)
    try:
        serial = read_serial(bench, bus)
        configured_node = protocol_parameter(bench, bus, 7)
        group = protocol_parameter(bench, bus, 8)
    except bench.BenchError as exc:
        detail = str(exc).replace('No node 5 reply', f'No node {node} reply', 1)
        raise SetupError(detail) from None
    if configured_node != node:
        raise SetupError(f'Node {node} reports configured ID {configured_node}. Check after reboot.')
    print(f'Node {node} serial {serial}, group {group}.', flush=True)
    if group in (FIRST_NODE, SECOND_NODE):
        raise SetupError(f'Node {node} group {group} overlaps a drive address')
    return serial


def check_pair(bench, bus):
    # Start with node 6 to avoid querying two drives still at factory node 5.
    second = read_address(bench, bus, SECOND_NODE)
    if second == bench.BENCH_SERIAL:
        raise SetupError(f'Original drive {second} is responding at node {SECOND_NODE}')
    first = read_address(bench, bus, FIRST_NODE)
    if first != bench.BENCH_SERIAL:
        raise SetupError(f'Expected original drive {bench.BENCH_SERIAL} at node {FIRST_NODE}, got {first}')
    print('PASS. Both bench drives have distinct CAN addresses.', flush=True)


def assign_isolated_second(bench, bus):
    select_node(bench, FIRST_NODE)
    serial = read_serial(bench, bus)
    if serial == bench.BENCH_SERIAL:
        raise SetupError(f'Drive {serial} is the original drive. Connect only the second drive.')

    configured_node = protocol_parameter(bench, bus, 7)
    group = protocol_parameter(bench, bus, 8)
    if group in (FIRST_NODE, SECOND_NODE):
        raise SetupError(f'Second drive group {group} overlaps a drive address')
    if configured_node == SECOND_NODE:
        print(f'Drive {serial} reports configured node {SECOND_NODE}. Power-cycle and run check.', flush=True)
        return
    if configured_node != FIRST_NODE:
        raise SetupError(f'Expected factory node {FIRST_NODE}, drive reports {configured_node}')
    if bench.parameter(bus, 0x06, 15) != 1:
        raise SetupError('Expected the second drive to have internal brake control enabled')
    bench.stationary(bus)
    bench.park(bus)
    if bench.output_state(bus) != 0:
        raise SetupError('Motor output must be off to save the node ID')

    payload = bytes([7, SECOND_NODE])
    try:
        bench.exchange(bus, 0x01, (2,), payload, prefix=payload)
    except (bench.BenchError, OSError) as exc:
        raise SetupError(f'Node change acknowledgment unverified. Power-cycle the isolated drive '
                         f'before retrying. {exc}') from None
    print(f'Drive {serial} acknowledged node {SECOND_NODE}. Power-cycle and run check with both drives.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'assign-isolated-second'))
    args = parser.parse_args()
    bench = load_bench()
    try:
        with open('/tmp/u1x12-uirobot-swap-bench.lock', 'a') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            iface = bench.ucan_interface()
            print(f'UCAN {iface} at {bench.CAN_BITRATE} bit/s.', flush=True)
            with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as bus:
                bus.bind((iface,))
                if args.action == 'check':
                    check_pair(bench, bus)
                else:
                    assign_isolated_second(bench, bus)
    except bench.BenchError as exc:
        raise SetupError(str(exc)) from None


if __name__ == '__main__':
    try:
        main()
    except (SetupError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'FAIL. {exc}') from None
