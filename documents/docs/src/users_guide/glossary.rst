Glossary
========

.. glossary::
   :sorted:

   Adapter
      Self-contained Python driver module stored under
      ``~/.opencapture/adapters/`` that translates OpenCapture lifecycle calls
      into vendor SDK or hardware protocol commands (for example, GenICam via
      Harvester or SCPI over USB serial).

   Autocorrelation mode
      Acquisition mode (``autocorrelation``) that fires two illumination pulses
      separated by ``interframe_us`` into a single camera exposure per sample.

   End-anchored timing
      Double-exposure pulse placement strategy that aligns Pulse 1 flush with
      the trailing edge of Frame A and places Pulse 2 at ``t1 + interframe_us``
      inside Frame B. Also called *frame-straddling*.

   GenTL producer (CTI)
      64-bit vendor transport binary (``.cti``) that exposes USB3 Vision or
      GigE Vision cameras through the GenICam GenTL standard.

   Interframe time
      Time separation ``dt`` (µs) between the centers of illumination Pulse 1
      and Pulse 2 in Double Exposure or Autocorrelation mode.

   LVTTL / TTL
      Digital output voltage levels selectable per synchronizer channel:
      ``LVTTL`` drives 3.3 V logic; ``TTL`` drives 5 V logic.

   PIV shutter
      Camera capability using an internal hardware sequencer to capture Frame A
      and Frame B on a single external trigger pulse.

   Profile
      Declarative JSON file under ``~/.opencapture/profiles/`` defining a
      camera, synchronizer, or laser model's capabilities, pin assignments, and
      timing limits without driver code.

   Project slot
      Logical camera identifier (``cam0`` through ``cam7``) inside a project
      used for synchronizer output mapping and TIFF filenames.

   Q-switch delay
      Interval between firing a flashlamp pump pulse and opening the Q-switch
      to emit a nanosecond laser pulse. Varying this delay adjusts pulse energy
      relative to peak population inversion.

   Single-shutter double pulse
      Double-exposure strategy for cameras without a hardware PIV shutter. The
      synchronizer emits two separate ``FrameStart`` triggers per pair, spaced
      by ``exposure_1 + minInterframeUs``.

   Trigger-to-exposure delay
      Internal camera latency (µs) between an active trigger edge on the GPIO
      input pin and the start of sensor exposure.

   Warm-up triggers
      Initial synchronizer cycles emitted before frame recording begins,
      typically used to thermally stabilize flashlamp-pumped Nd:YAG lasers.
