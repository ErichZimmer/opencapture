export function createCalibrationSettings(body, initialCalibration, post, saveCalibration) {
    const timings = body.querySelectorAll('[name="cal-timing"]');
    const retain = body.querySelector('#cal-retain');
    const rate = body.querySelector('#cal-rate');
    const z = body.querySelector('#cal-z');
    const units = body.querySelector('#cal-units');
    const camera = body.querySelector('#cal-camera');

    let timing = initialCalibration.timing === 'triggered' ? 'triggered' : 'timed';
    let preferredCamera = initialCalibration.camera ?? null;
    let lastValidRate = typeof initialCalibration.rateHz === 'number'
        && Number.isFinite(initialCalibration.rateHz)
        && initialCalibration.rateHz > 0
        ? initialCalibration.rateHz
        : 1;
    let settingsWrite = Promise.resolve();

    for (const radio of timings) {
        radio.checked = radio.value === timing;
    }

    retain.checked = initialCalibration.retain !== undefined ? Boolean(initialCalibration.retain) : true;
    rate.value = initialCalibration.rateHz ?? 1;
    z.value = initialCalibration.z ?? '';
    if (initialCalibration.units) {
        units.value = initialCalibration.units;
    }

    function matchesCamera(item) {
        return item.slot === camera.value;
    }

    function setCameraList(group, snapshot) {
        const entries = group ? group.frames : snapshot.cameras;
        const previous = entries.find(matchesCamera);
        const slots = new Set();
        for (const frame of group?.frames ?? []) {
            slots.add(frame.slot);
        }
        for (const assigned of snapshot.cameras) {
            slots.add(assigned.slot);
        }

        camera.replaceChildren();
        for (const slot of slots) {
            camera.add(new Option(slot, slot));
        }

        if (previous) {
            camera.value = previous.slot;
        } else if (preferredCamera && slots.has(preferredCamera)) {
            camera.value = preferredCamera;
            preferredCamera = null;
        }

        camera.disabled = slots.size === 0;
    }

    function render(snapshot, running) {
        for (const radio of timings) {
            radio.checked = radio.value === timing;
        }

        retain.checked = snapshot.retain;
        rate.closest('label').hidden = timing === 'triggered';
        rate.disabled = running;
    }

    function readSettings() {
        if (z.validity.badInput || (z.value !== '' && !Number.isFinite(z.valueAsNumber))) {
            throw new Error('Enter a numeric Z position or leave it blank.');
        }

        return {
            z: z.value === '' ? null : z.valueAsNumber,
            units: units.value
        };
    }

    async function applySettings() {
        const draft = readSettings();
        const saved = settingsWrite.then(function saveInOrder() {
            return post('settings', draft);
        });

        settingsWrite = saved.catch(function allowNextEdit() {
            // The caller reports this failure. A corrected draft can still be saved.
        });

        return saved;
    }

    function readCalibrationDraft() {
        const parsedRate = rate.value.trim() === '' ? lastValidRate : rate.valueAsNumber;
        const rateHz = Number.isFinite(parsedRate) && parsedRate > 0 ? parsedRate : lastValidRate;
        lastValidRate = rateHz;

        const rawZ = z.value.trim();
        const parsedZ = rawZ === '' ? null : Number(rawZ);
        const position = parsedZ !== null && Number.isFinite(parsedZ) ? parsedZ : null;

        return {
            timing,
            retain: retain.checked,
            rateHz,
            z: position,
            units: units.value,
            camera: camera.value || null
        };
    }

    async function persistCalibration() {
        if (typeof saveCalibration !== 'function') {
            return;
        }

        await saveCalibration(readCalibrationDraft());
    }

    function readFrequency() {
        const frequency = timing === 'timed' ? rate.valueAsNumber : null;
        if (timing === 'timed' && (!Number.isFinite(frequency) || frequency <= 0)) {
            throw new Error('Choose a positive, finite acquisition rate.');
        }

        return frequency;
    }

    function setRateLimits(limits) {
        rate.min = limits[0] ?? '';
        rate.max = limits[1] ?? '';
    }

    function hasInitialPosition() {
        return z.value.trim() !== '' || units.value !== 'mm';
    }

    return {
        elements: {timings, retain, rate, z, units, camera},
        getTiming() {
            return timing;
        },
        setTiming(value) {
            timing = value;
        },
        getCameraSlot() {
            return camera.value;
        },
        matchesCamera,
        setCameraList,
        setRateLimits,
        render,
        applySettings,
        persistCalibration,
        readFrequency,
        hasInitialPosition
    };
}
