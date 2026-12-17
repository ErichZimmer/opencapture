from time import monotonic, sleep

from ..acquisition.controller import QUIESCENT
from ..acquisition.sequence import camera_only_plan, synchronizer_config
from ..adapters.registry import selected_synchronizer
from ..validation import ProjectError, saved_synchronizer_selector
from .cameras import camera_wiring


__all__ = [
    'CalibrationSynchronizer',
]


class CalibrationSynchronizer:
    def __init__(
        self,
        wiring: dict,
        catalog: dict,
        registry,
        assignments: dict,
    ) -> None:
        self.wiring = wiring
        fallback = wiring['pulseWidthUs']
        self.widths = {
            device: row['profile'].get('triggerTtlWidthUs', fallback)
            for device, row in assignments.items()
        }
        self.max_width = max(self.widths.values(), default=fallback)

        self.devices = {row['id']: row for row in catalog['devices']}
        self.profiles = {row['id']: row for row in catalog['profiles']}
        self.registry = registry
        self.capture = None
        self.connection = None

    def open(self, assignment: dict) -> None:
        device = self.devices.get(assignment['deviceId'])
        if device is None:
            raise ProjectError('Assign a synchronizer to this project.')

        self.assignment = assignment
        identifier = self.profiles[assignment['profileId']]['adapter']
        adapter = selected_synchronizer(identifier, self.registry)
        selector = saved_synchronizer_selector(device, identifier)
        expected = self.wiring.get('syncIdentity')
        if expected is None:
            adapter.validate_selector(selector)

        self.capture = adapter()
        connection = self.capture.open(selector)
        connection.__enter__()
        self.connection = connection

        identity = self.capture.identity or selector
        if expected is not None and identity != expected:
            msg = 'Synchronizer identity differs from host wiring.'
            raise RuntimeError(msg)
        if self.capture.status() not in QUIESCENT:
            msg = 'The synchronizer must be idle before calibration.'
            raise RuntimeError(msg)

        self.features = self.capture.capabilities(self.wiring)

    @property
    def supports_trigger(self) -> bool:
        return self.features.software_trigger

    def rate_limits(self) -> tuple[float, float]:
        maximum = 1_000_000 / (self.max_width + 1)
        if self.features.max_rate_hz is not None:
            maximum = min(maximum, self.features.max_rate_hz)

        return self.features.min_rate_hz or 0, maximum

    def prepare_camera_triggers(
        self,
        cameras: list[dict],
        mode: str,
        rate: float | None,
    ) -> None:
        if 'software' not in self.features.start_modes:
            msg = 'Calibration requires synchronizer software start.'
            raise ProjectError(msg)

        assignments = self.assignment['outputs']
        functions = {'camera-' + camera['slot'][3:] for camera in cameras}
        routed = []

        for camera in cameras:
            channel = camera_wiring(self.wiring, camera)['output']
            if channel is None:
                slot = camera['slot']
                msg = f'Assign a synchronizer output for {slot}.'
                raise ProjectError(msg)

            routed_to = (
                assignments[channel - 1]
                if channel <= len(assignments)
                else None
            )
            if routed_to not in functions:
                msg = 'A wired output has no participating camera.'
                raise ProjectError(msg)

            width = self.widths[camera['deviceId']]
            routed.append({
                'profile': {'triggerTtlWidthUs': width},
                'opensync_output': channel,
                'trigger_edge': 'rising',
            })

        plan = camera_only_plan(
            routed,
            assignments,
            mode,
            rate,
            self.max_width,
            self.wiring.get('outputLevel', 'LVTTL'),
            self.profiles[self.assignment['profileId']],
        )
        signals = plan['synchronizer']
        if (
            'outputLevel' not in self.wiring
            and 'outputLevels' in self.assignment
        ):
            signals['output_levels'] = self.assignment['outputLevels']

        for kind in ('trigger', 'gate'):
            key = f'{kind}Voltages'
            if signals[kind] and key in self.assignment:
                signals[f'{kind}_voltages'] = self.assignment[key]

        clock, pulses = synchronizer_config(plan)
        self.capture.load(clock, pulses)

    def start(self) -> None:
        self.capture.arm()
        self.capture.start()
        deadline = monotonic() + 3

        while monotonic() < deadline:
            status = self.capture.status()
            if status == 'RUNNING':
                self.next_status = monotonic() + 0.5
                return
            if status not in ('ARMING', 'IDLE'):
                msg = (
                    'Calibration could not start. Device reported '
                    f'{status}.'
                )
                raise RuntimeError(msg)

            sleep(0.015)

        raise RuntimeError('Synchronizer did not confirm sequence start.')

    def trigger(self) -> None:
        if not self.supports_trigger:
            raise RuntimeError('The synchronizer has no software trigger.')

        self.capture.trigger()

    def check_running(self) -> None:
        if monotonic() < self.next_status:
            return

        self.next_status = monotonic() + 0.5
        status = self.capture.status()
        if status != 'RUNNING':
            msg = f'Synchronizer calibration reported {status}.'
            raise RuntimeError(msg)

    def stop_and_verify(self) -> None:
        if self.capture is not None:
            status = self.capture.stop()
            if status is None:
                status = self.capture.status()
            if status not in QUIESCENT:
                msg = f'Calibration stop was not confirmed: {status}.'
                raise RuntimeError(msg)

    def close(self) -> None:
        if self.connection is not None:
            connection, self.connection = self.connection, None
            connection.__exit__(None, None, None)
        elif self.capture is not None:
            self.capture.close()

        self.capture = None
