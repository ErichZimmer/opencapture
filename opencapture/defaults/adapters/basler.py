from opencapture.adapters.genicam import GenICamAdapter, GenTLStream


__all__ = [
    'BaslerAdapter',
    'GenTLStream',
    'camera_adapter',
]

_SEQUENCER_CONFIG_NODES = (
    'SequencerSetSelector',
    'SequencerPathSelector',
    'SequencerTriggerSource',
    'SequencerSetNext',
    'SequencerSetSave',
)


class BaslerAdapter(GenICamAdapter):
    """
    Basler GenICam camera adapter with SFNC Path-0/Path-1 PIV burst sequencer.
    """

    def configure_shutter(self, mode: str) -> None:
        if mode == 'piv_fixed':
            msg = (
                'Basler PIV shutter uses an adjustable first exposure; '
                'disable Fixed Exposures in the camera profile.'
            )
            raise ValueError(msg)
        if mode not in ('single', 'piv_adjustable'):
            msg = f'Unsupported shutter mode {mode!r}.'
            raise ValueError(msg)

        self.shutter_mode = mode

    def _setup_sequencer_exposure_1(self, exposure_us: float) -> None:
        self.nodes.SequencerSetSelector.value = 0
        self._write_sequencer_exposure(exposure_us)

        self.nodes.SequencerPathSelector.value = 0
        source = self.nodes.SequencerTriggerSource

        if self._enum_available(source, 'SoftwareSignal1'):
            source.value = 'SoftwareSignal1'
        elif self._enum_available(source, 'Off'):
            source.value = 'Off'

        self.nodes.SequencerPathSelector.value = 1
        source.value = 'FrameStart'
        self.nodes.SequencerSetNext.value = 1

        self.nodes.SequencerSetSave.execute()

    def _setup_sequencer_exposure_2(self, exposure_us: float) -> None:
        self.nodes.SequencerSetSelector.value = 1
        self._write_sequencer_exposure(exposure_us)

        self.nodes.SequencerPathSelector.value = 1
        self.nodes.SequencerSetNext.value = 0

        self.nodes.SequencerSetSave.execute()

    def _setup_sequencer(self, exp1_us: float, exp2_us: float) -> None:
        self._unlock_sequencer()
        try:
            missing = [
                name
                for name in _SEQUENCER_CONFIG_NODES
                if self.optional(name) is None
            ]
            if missing:
                names = ', '.join(missing)
                msg = (
                    f'{self.serial}: PIV sequencer requires unavailable '
                    f'features ({names}).'
                )
                raise ValueError(msg)

            self._setup_sequencer_exposure_1(exp1_us)
            self._setup_sequencer_exposure_2(exp2_us)

            start_set = self.optional('SequencerSetStart')
            if start_set is not None:
                start_set.value = 0

        except Exception:
            self._disable_sequencer()
            raise

        self._lock_sequencer()

    def _set_exposure_1(self, exposure_us: float) -> None:
        self._unlock_sequencer()
        try:
            self.nodes.SequencerSetSelector.value = 0
            loader = self.optional('SequencerSetLoad')
            
            if loader is not None:
                loader.execute()

            self._write_sequencer_exposure(exposure_us)
            self.nodes.SequencerSetSave.execute()
        except Exception:
            self._disable_sequencer()
            raise

        self._lock_sequencer()


camera_adapter = BaslerAdapter
