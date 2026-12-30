import json
import os
import sys
import threading
from concurrent.futures import wait
from contextlib import redirect_stdout
from functools import partial
from pathlib import Path

from filelock import FileLock, Timeout

from ..host import start_device_operation
from ..validation import ProjectError, camera_identity
from .cti import camera_route, open_producer, producer_paths
from .registry import (
    AdapterRegistry,
    camera_class,
    selected_camera,
    synchronizer_class,
)


__all__ = [
    'DISCOVERY_TIMEOUT',
    'DeviceInventory',
    'HOST_BUSY',
    'scan_genicam',
    'scan_registered_devices',
]

DISCOVERY_TIMEOUT = 5.0
HOST_BUSY = (
    'The capture host is busy. '
    'Stop the camera utility before refreshing devices.'
)
_CONNECTION_NAMES = {
    'U3V': 'USB3',
    'GEV': 'GigE',
}


def _describe_genicam_device(path, info):
    key = camera_route(path, info)
    vendor = info.vendor.strip()
    model = info.model.strip()
    transport = info.tl_type
    connection = _CONNECTION_NAMES.get(transport, transport)

    return key, {
        'id': key,
        'name': f'{vendor} {model}'.strip(),
        'model': model,
        'vendor': vendor,
        'serial': info.serial_number.strip(),
        'port': f'{path.name} · {info.parent.id_}',
        'connected': True,
        'connection': connection,
    }


def scan_genicam(producers=None) -> tuple[list[dict], list[str]]:
    devices = {}
    issues = []
    if producers is None:
        producers = producer_paths()
    if not producers:
        issues.append(
            'GenTL producers were not found. '
            'Install a 64-bit GenTL camera SDK (GENICAM_GENTL64_PATH) '
            'or use opencapture install-cti to register a vendor bundle.'
        )

    for entry in dict.fromkeys(producers):
        path = Path(entry)
        try:
            with open_producer(path.resolve()) as producer:
                for index, info in enumerate(producer.device_info_list, 1):
                    try:
                        key, record = _describe_genicam_device(path, info)
                        devices[key] = record
                    except Exception as error:
                        issues.append(f'{path.name}, camera {index}: {error}')
        except Exception as error:
            issues.append(f'{path.name}: {error}')

    return list(devices.values()), issues


def scan_registered_devices(state_root: Path, lock_path: Path) -> dict:
    adapters = AdapterRegistry.available(state_root)
    return DeviceInventory(lock_path, adapters).refresh()


def _deduplicate_devices(result, key):
    by_id = {}
    for device in result[key]:
        by_id.setdefault(device['id'], device)

    result[key] = list(by_id.values())


class DeviceInventory:
    def __init__(
        self,
        lock_path: str | Path,
        adapters: AdapterRegistry,
    ) -> None:
        self.adapters = adapters
        self.lock = threading.Lock()
        self.host = FileLock(
            lock_path,
            timeout=0,
            preserve_lock_file=os.name == 'nt',
        )
        self.latest = None
        self.pending = None

    def snapshot(self, refresh: bool = False) -> dict:
        with self.lock:
            if self.latest is not None and not refresh:
                return self.latest

            if self.pending is None:
                self.pending = start_device_operation(
                    self.refresh,
                    'device-discovery',
                )
            pending = self.pending

        done, _ = wait([pending], timeout=DISCOVERY_TIMEOUT)
        if done:
            # A timed-out scan stays available for the next Refresh.
            with self.lock:
                if self.pending is pending:
                    self.pending = None

            try:
                return pending.result()
            except Timeout:
                msg = HOST_BUSY
                status = 409
        else:
            msg = (
                'Device discovery is still pending. '
                'Refresh after the scan finishes.'
            )
            status = 503

        if refresh:
            raise ProjectError(msg, status)

        return {
            'devices': [],
            'cameraDevices': [],
            'issues': [msg],
            'producers': [],
        }

    def refresh(self) -> dict:
        result = {
            'devices': [],
            'cameraDevices': [],
            'issues': [],
            'producers': [],
        }
        with self.host:
            self._scan(result)

        with self.lock:
            self.latest = result

        return result

    def verify_camera_profile(
        self,
        slot: str,
        device: dict,
        profile: dict,
    ) -> None:
        if not device.get('connected'):
            return

        adapter_id = profile['adapter']
        driver = selected_camera(adapter_id, self.adapters)
        assignment = {
            'alias': slot,
            'device_id': device['id'],
            'serial': device.get('serial') or '',
            'profile': profile,
            'sensor_binning': False,
        }

        try:
            with self.host:
                adapter = driver()
                with adapter.open(assignment):
                    width, height = adapter._check_resolution()
        except Timeout as error:
            raise ProjectError(HOST_BUSY, 409) from error
        except NotImplementedError:
            return
        except ProjectError:
            raise
        except Exception as error:
            profile_name = profile['name']
            msg = (
                f'Could not verify {slot} against profile '
                f'{profile_name}: {error}'
            )
            raise ProjectError(msg) from error

        expected = (profile['resolutionX'], profile['resolutionY'])
        if (width, height) != expected:
            label = device.get('name') or device['id']
            exp_w, exp_h = expected
            msg = (
                f'Invalid profile for {slot} ({label}): '
                'resolution does not match '
                f'(camera is {width} × {height}, '
                f'profile is {exp_w} × {exp_h}).'
            )
            raise ProjectError(msg)

    def _scan(self, result):
        registry = self.adapters
        seen_scans = set()
        for entry in registry.catalog()['adapters']:
            identifier = entry['id']
            name = entry['name']
            try:
                module = registry.load(identifier)

                adapter = synchronizer_class(module)
                if adapter is not None:
                    scan_func = getattr(
                        adapter.scan,
                        '__func__',
                        adapter.scan,
                    )
                    scan_key = ('devices', scan_func)
                    if scan_key not in seen_scans:
                        seen_scans.add(scan_key)
                        self._collect(result, 'devices', name, adapter.scan)

                camera = camera_class(module)
                if camera is not None:
                    scan = camera.scan
                    scan_func = getattr(scan, '__func__', scan)
                    producers = getattr(camera, 'producer_paths', None)
                    if producers is not None:
                        paths = tuple(producers(registry.state))
                        result['producers'].extend(str(path) for path in paths)
                        scan_key = ('cameraDevices', scan_func, paths)
                        scan = partial(scan, paths)
                    else:
                        scan_key = ('cameraDevices', scan_func, ())

                    if scan_key not in seen_scans:
                        seen_scans.add(scan_key)
                        self._collect(result, 'cameraDevices', name, scan)
            except Exception as error:
                result['issues'].append(f'{name}: {error}')

        result['producers'] = list(dict.fromkeys(result['producers']))
        _deduplicate_devices(result, 'devices')
        _deduplicate_devices(result, 'cameraDevices')

    @staticmethod
    def _collect(result, key, name, scan):
        try:
            records, issues = scan()
            for record in records:
                identifier = record.get('id')
                if not isinstance(identifier, str) or not identifier.strip():
                    kind = (
                        'camera' if key == 'cameraDevices' else 'synchronizer'
                    )
                    msg = f'A {kind} must report a stable device ID.'
                    raise ValueError(msg)

                if key == 'cameraDevices':
                    try:
                        camera_identity(record)
                    except ProjectError as error:
                        result['issues'].append(
                            f'{name}, camera {identifier!r}: {error}'
                        )
                        continue

                result[key].append(dict(record))

            result['issues'].extend(f'{name}: {issue}' for issue in issues)
        except Exception as error:
            result['issues'].append(f'{name}: {error}')


if __name__ == '__main__':
    state_root, lock_path, caller_directory = map(Path, sys.argv[1:])
    try:
        os.chdir(caller_directory)
        with redirect_stdout(sys.stderr):
            inventory = scan_registered_devices(state_root, lock_path)
    except Timeout:
        sys.exit(HOST_BUSY)
    except (OSError, ProjectError) as error:
        sys.exit(str(error))

    print(json.dumps(inventory, indent=2))
