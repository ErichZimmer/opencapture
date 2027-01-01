Equipment profiles and hardware adapters
========================================

Profiles define hardware capabilities across every project on the capture
host; device assignments bind specific physical cameras and synchronizers to
one project. For the conceptual split between profiles and adapters, see
:doc:`concepts`.

.. warning::

   Export any custom camera user sets with your vendor utility (such as Basler
   pylon Viewer) before connecting a camera to OpenCapture. The built-in
   GenICam adapter loads the camera's factory ``Default`` user set on both
   connect and close so runs start from a known hardware state.

Manage camera profiles
----------------------

Select **Profiles → Camera Profiles...** to create, duplicate, or edit shared
camera definitions.

.. figure:: ../_static/opencapture_profiles.png
   :alt: Profiles menu dropdown showing Camera Profiles, Synchronizer Profiles, and Laser Profiles.
   :class: opencapture-hero
   :width: 55%
   :align: center

   The **Profiles** menu.

.. figure:: ../_static/opencapture_profiles_camera.png
   :alt: Camera Profiles dialog showing resolution, supported bit depths, binning, gain, trigger input, shutter mode, and per-bit-depth timing fields.
   :class: opencapture-hero
   :width: 76%
   :align: center

   The **Camera Profiles** editor.

Enter values from your camera datasheet:

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Field
     - Description
   * - **Profile name** / **Adapters**
     - Dropdown label and driver binding (``Basler`` for PIV-sequencer Basler
       cameras, ``Generic GenICam`` for single-shutter GenICam cameras).
   * - **Resolution X / Y**
     - Full native sensor dimensions in pixels. Verified against the live
       camera during assignment.
   * - **Supported bit depths**
     - Unpacked monochrome formats (``Mono8`` is required; add ``Mono10`` or
       ``Mono12`` as supported).
   * - **2x2 Binning**
     - Enables the **Sensor Binning** option in per-camera project settings.
   * - **Gain (min / max dB)**
     - Manual gain bounds enforced during configuration. Auto-gain is disabled
       during capture.
   * - **Trigger input / TTL width**
     - Physical GPIO line number wired from the synchronizer (for example,
       ``4`` for ``Line4``) and trigger pulse duration (µs).
   * - **Single shutter**
     - Min, max, and default exposure (µs) for single-shutter modes.
   * - **PIV shutter**
     - Enable only if the camera supports a hardware-sequenced double shutter
       on one trigger. Set fixed or adjustable ``Exposure 1`` bounds (µs).
   * - **Timing by bit depth**
     - Per-format ``Trigger to exposure delay (µs)``, ``Min interframe time
       (µs)``, ``Max FPS · Single shutter``, and ``Max FPS · Double shutter``.

Shipped camera profiles:

.. list-table::
   :widths: 22 14 14 10 12 14 14
   :header-rows: 1

   * - Profile
     - Adapter
     - Sensor (px)
     - Line
     - PIV shutter
     - Delay (µs)
     - Min gap (µs)
   * - ``acA1920-150um``
     - ``Basler``
     - 1984 × 1264
     - ``Line4``
     - Yes
     - 3.4 (8/10-bit)
     - 91 (8/10-bit)
   * - ``acA2500-60um``
     - ``Basler``
     - 2592 × 2048
     - ``Line4``
     - Yes
     - 3.4 (8/10-bit)
     - 91 (8/10-bit)
   * - ``a2A1920-160umPRO``
     - ``Basler``
     - 1920 × 1200
     - ``Line2``
     - Yes
     - 18 (8-bit) / 20 (12-bit)
     - 65 (8-bit) / 130 (12-bit)
   * - ``a2A1920-160umBAS``
     - ``Generic GenICam``
     - 1920 × 1200
     - ``Line1``
     - No
     - 18 (8-bit) / 20 (12-bit)
     - 65 (8-bit) / 130 (12-bit)

Manage synchronizer profiles
----------------------------

Select **Profiles → Synchronizer Profiles...** to define output channel count,
external trigger/gate availability, and internal/external clock rate bounds.

.. figure:: ../_static/opencapture_profiles_sync.png
   :alt: Synchronizer Profiles dialog showing OpenSync with 8 output channels, external trigger and gate checkboxes, and trigger rate limits.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Synchronizer Profiles** editor.

The shipped ``OpenSync`` profile configures 8 output channels, external trigger
and gate inputs, and a ``0.0625 Hz`` to ``3.125 MHz`` clock range.

Manage laser profiles
---------------------

Select **Profiles → Laser Profiles...** and choose either **Flashlamp**
(dual-cavity Nd:YAG) or **Diode** (pulsed LED or diode laser).

.. figure:: ../_static/opencapture_profiles_laser_flashlamp.png
   :alt: Laser Profiles dialog in Flashlamp mode showing pulse separation, Oscillator 1 and 2 delays, and repetition frequency.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Laser Profiles** editor (**Flashlamp** mode).

For **Flashlamp** lasers (for example, shipped ``EverGreen 200``: 1 Hz minimum,
15 Hz fundamental, 10 µs minimum separation, 135 µs full-power / 350 µs
low-power lamp-to-Q-switch delay), enter:

* **Pulse separation (min / max µs)** — Allowed spacing between Cavity 1 and
  Cavity 2 light pulses.
* **Oscillator 1 & Oscillator 2** — ``Flashlamp TTL pulse width``,
  ``Q-switch TTL pulse width``, ``Q-switch to light delay``, and
  ``Lamp-to-Q-switch delay`` at 100% (full power) and 0% (low power).
* **Repetition frequency (Minimum / Fundamental Hz)** — Operating rate bounds
  used to cap full-ROI trigger rates.

.. figure:: ../_static/opencapture_profiles_laser_diode.png
   :alt: Laser Profiles dialog in Diode mode showing pulse separation, pulse duration, and repetition frequency limits.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Laser Profiles** editor (**Diode** mode).

For **Diode** illuminators (for example, shipped ``OpenLDS``: 1 µs minimum
separation, 0.5–100 µs pulse duration, 250 kHz maximum frequency), enter:

* **Pulse separation (min / max µs)** — Minimum recovery interval between
  consecutive pulses on the same channel.
* **Pulse duration (min / max µs)** — Optional optical pulse-width bounds.
* **Repetition frequency (min / max Hz)** — Optional frequency limits. Leave
  blank for continuous-duty drivers where camera readout rate sets the limit.

Assign cameras and set sensor parameters
----------------------------------------

.. figure:: ../_static/opencapture_devices.png
   :alt: Devices menu dropdown showing Assign Cameras, Assign Synchronizers, and Discovery Details.
   :class: opencapture-hero
   :width: 55%
   :align: center

   The **Devices** menu.

1. Select **Devices → Assign Cameras...**.

   .. figure:: ../_static/opencapture_devices_cam.png
      :alt: Assign Cameras dialog showing a detected USB3 Basler acA2500-60um bound to profile acA2500-60um and slot cam0.
      :class: opencapture-hero
      :width: 72%
      :align: center

      The **Assign Cameras** dialog.

2. Click **Refresh** to scan connected cameras under the host lock.
3. For each camera you want to use, select a matching **Camera profile** and a
   logical **Project slot** (``cam0`` through ``cam7``).
4. Click **Save**.

   **Verify:** Under **Assigned Devices**, each bound camera shows
   ``Profile matched``. If sensor dimensions differ from the profile,
   assignment is rejected immediately.

5. To tune per-project sensor parameters offline, click ``devices/camN.json`` in
   the project tree and adjust:

   * **Exposure (µs)** — First-frame exposure time, bounded by the profile (and
     by PIV exposure bounds when PIV shutter is enabled).
   * **Bit Depth** — Unpacked format (``Mono8``, ``Mono10``, ``Mono12``). Also
     selects the corresponding row in the profile's timing table.
   * **Gain (dB)** — Manual gain within profile bounds.
   * **Sensor Binning** — Optional 2×2 hardware binning (if enabled in the
     profile).
   * **Region of interest** — Inclusive ``xStart``/``yStart`` and exclusive
     ``xEnd``/``yEnd`` in output pixels, or blank for full sensor. Reducing
     vertical height speeds up readout on most CMOS sensors.

Assign a synchronizer and wire outputs
--------------------------------------

1. Select **Devices → Assign Synchronizers...**.

   .. figure:: ../_static/opencapture_devices_sync.png
      :alt: Assign Synchronizer dialog showing a registered OpenSync device on COM6, EverGreen 200 laser profile, and output channel assignments.
      :class: opencapture-hero
      :width: 75%
      :align: center

      The **Assign Synchronizer** dialog.

2. Locate your synchronizer under **Unregistered Devices**, confirm its serial
   port and ``*IDN?`` identity string, select a **Device profile** (for
   example, ``OpenSync``), and click **Register**.
3. Select the **Laser profile** installed on your bench.

.. warning::

   Verify the **Output mode** (``LVTTL (3.3 V)`` vs. ``TTL (5 V)``) against
   every connected camera GPIO and laser-controller datasheet before cabling
   or saving live wiring. Driving a 3.3 V input with 5 V can permanently damage
   the receiver; driving a 5 V input with 3.3 V can cause missed triggers.

4. Map each physical BNC channel to its role (``cam0`` through ``cam7``,
   ``Diode 1``, ``Flashlamp 1/2``, ``Q-switch 1/2``, or ``Unassigned``), set
   its **Output mode**, and toggle **Gated** inhibit as needed.

   Every assigned camera slot must be mapped to an output channel, and
   double-exposure flashlamp runs require both oscillator flashlamp and
   Q-switch outputs.

5. If using external triggering or gating, set **External trigger** edge
   polarity (``Disabled``, ``Rising``, or ``Falling``), **Gate** polarity
   (``Disabled``, ``Active high``, or ``Active low``), and input voltage
   thresholds.
6. Click **Save** to write ``devices/opensync.json``.

Inspect device discovery
------------------------

If a camera or synchronizer does not appear during assignment, select
**Devices → Discovery Details...** (or run ``opencapture devices`` in a
terminal).

.. figure:: ../_static/opencapture_devices_discover.png
   :alt: Device Discovery dialog showing a detected camera, OpenSync on COM6, and active GenTL producer paths.
   :class: opencapture-hero
   :width: 68%
   :align: center

   The **Device Discovery** dialog.

The dialog lists detected devices with serial numbers and ports, active
``.cti`` producer paths from ``GENICAM_GENTL64_PATH`` and
``~/.opencapture/adapters/cti/``, and any adapter errors such as busy serial
ports or missing runtime libraries. Click **Refresh** after fixing cabling or
closing competing vendor software.

Install hardware adapters
-------------------------

OpenCapture ships with three default adapters: ``Basler``, ``Generic GenICam``,
and ``OpenSync``.

.. figure:: ../_static/opencapture_adapters.png
   :alt: Adapters menu dropdown showing Manage Adapters and shortcuts for GenICam and OpenSync.
   :class: opencapture-hero
   :width: 55%
   :align: center

   The **Adapters** menu.

To install a new or updated Python adapter file:

1. Select **Adapters → Manage Adapters...**.

   .. figure:: ../_static/opencapture_adapters_manage.png
      :alt: Adapters dialog showing installed GenICam and OpenSync adapters, installed path, and Python file browser.
      :class: opencapture-hero
      :width: 72%
      :align: center

      The **Adapters** management dialog.

2. Under **New Adapter**, click **Browse...** and select the ``.py`` file.
3. Save to validate the module contract, copy it into
   ``~/.opencapture/adapters/``, and record its SHA-256 digest in
   ``~/.opencapture/manifest.json``.
4. Open the relevant profile in **Profiles** and select the new adapter.

From the command line, run:

.. code-block:: console

   opencapture serve --install-adapter <adapter_id> path/to/adapter.py

To write your own camera or synchronizer adapter, see
:doc:`../modules/adapters`.
