import {bindCapture, confirmCaptureStart, showApply} from './acquisition.js';
import {fullRoiMaxRateHz} from './device-cards.js';
import {showError} from './dialog.js';

export function createAcquisitionForm({
    element,
    form,
    continueOnFault,
    keepIncomplete,
    status,
    actions,
    getSnapshot,
    onRefreshImages,
    onCaptureState
}) {
    const controls = form.elements;
    const acquisitionNumbers = {
        interframeUs: controls.namedItem('spacing'),
        diodePulseDurationUs: controls.namedItem('diode-duration'),
        pulseEnergyPercent: controls.namedItem('energy'),
        sampleCount: controls.namedItem('samples'),
        repetitionFrequencyHz: controls.namedItem('frequency'),
        triggerSkips: controls.namedItem('skips'),
        triggerDelayUs: controls.namedItem('delay'),
        warmUpTriggers: controls.namedItem('warm-up')
    };
    const triggerMode = controls.namedItem('trigger-mode');
    const mode = controls.namedItem('mode');
    const saveTiffs = controls.namedItem('save-tiffs');
    const sendLive = controls.namedItem('send-live');
    const sampleCountLabel = form.querySelector('#samples-label');
    const primary = form.querySelector('#capture-start-stop');
    const save = form.querySelector('#capture-save');
    const apply = form.querySelector('#capture-apply');
    const startMode = form.querySelector('#capture-start-mode');

    let acquisitionProject;
    let acquisitionEdited = false;
    let savingAcquisition = false;

    const capture = bindCapture(
        element,
        primary,
        saveAcquisition,
        onRefreshImages,
        onCaptureState
    );

    function syncCaptureControls() {
        acquisitionNumbers.interframeUs.disabled = mode.value === 'single_exposure';
        sampleCountLabel.textContent = mode.value === 'double_exposure_ab' ? 'Pair count' : 'Samples';

        const triggered = triggerMode.value === 'triggered';
        acquisitionNumbers.repetitionFrequencyHz.disabled = triggered;
        acquisitionNumbers.triggerSkips.disabled = !triggered;
        acquisitionNumbers.triggerDelayUs.disabled = !triggered;
        const rateNotice = form.querySelector('#external-trigger-rate');
        const maxRate = fullRoiMaxRateHz(getSnapshot(), mode.value);
        rateNotice.textContent = `Full ROI max trigger rate: ${maxRate ? `${maxRate} Hz` : 'unspecified'}`;
        rateNotice.hidden = !triggered;
    }

    function restoreAcquisition(acquisition) {
        form.reset();
        startMode.value = acquisition?.start ?? 'software';
        const continueChecked = acquisition?.onOvertrigger === 'continue';
        continueOnFault.setAttribute('aria-checked', String(continueChecked));
        const keepChecked = acquisition?.keepIncompleteCapture === true;
        keepIncomplete.setAttribute('aria-checked', String(keepChecked));

        if (acquisition) {
            const timingFields = ['repetitionFrequencyHz', 'triggerSkips', 'triggerDelayUs', 'warmUpTriggers'];
            for (const [key, input] of Object.entries(acquisitionNumbers)) {
                const fallback = timingFields.includes(key) ? input.defaultValue : '';
                input.value = acquisition[key] ?? fallback;
            }

            const delay = acquisitionNumbers.triggerDelayUs;
            if (delay.valueAsNumber === 0) {
                delay.value = delay.defaultValue;
            }

            triggerMode.value = acquisition.triggerMode;
            mode.value = acquisition.mode;
            saveTiffs.checked = acquisition.saveTiffs;
        }

        sendLive.checked = false;
        sendLive.disabled = true;
        syncCaptureControls();
    }

    function readAcquisition() {
        const continueChecked = continueOnFault.getAttribute('aria-checked') === 'true';
        const draft = {
            start: startMode.value,
            triggerMode: triggerMode.value,
            mode: mode.value,
            onOvertrigger: continueChecked ? 'continue' : 'stop',
            keepIncompleteCapture: keepIncomplete.getAttribute('aria-checked') === 'true',
            saveTiffs: saveTiffs.checked,
            sendLive: false
        };

        for (const [key, input] of Object.entries(acquisitionNumbers)) {
            const invalid = input.validity.badInput || (input.value !== '' && !input.validity.valid);
            const inactiveRate = key === 'repetitionFrequencyHz' && input.valueAsNumber <= 0;
            if (input.disabled && (invalid || inactiveRate)) {
                draft[key] = acquisitionProject.acquisition?.[key] ?? null;
            } else {
                draft[key] = input.value === '' ? null : input.valueAsNumber;
            }
        }

        return draft;
    }

    function setSavingAcquisition(saving) {
        savingAcquisition = saving;
        // Stop must stay reachable even if a settings or Start response stalls.
        for (const control of form.elements) {
            if (control !== primary) {
                control.inert = saving;
            }
        }

        const hasSnapshot = Boolean(getSnapshot());
        continueOnFault.disabled = !hasSnapshot || saving;
        keepIncomplete.disabled = !hasSnapshot || saving;
    }

    async function saveAcquisition(trigger) {
        if (!acquisitionProject || savingAcquisition || !form.reportValidity()) {
            return;
        }

        const draft = readAcquisition();
        const previousStatus = status.textContent;

        setSavingAcquisition(true);
        status.textContent = 'Saving acquisition settings…';

        let saved;
        try {
            saved = await actions.saveAcquisition(acquisitionProject, draft);
            status.textContent = 'Acquisition settings saved';

            if (trigger === apply) {
                if (!saved.synchronizer.deviceId) {
                    status.textContent = 'Project saved. No synchronizer assigned.';
                    return;
                }

                status.textContent = 'Project saved. Sending to synchronizer…';
                const ready = await showApply(saved, draft.start, trigger);
                status.textContent = ready ? 'Project saved. Settings accepted.' : 'Project saved. Send failed.';
            } else if (trigger === primary) {
                if (!draft.saveTiffs) {
                    throw new Error('Enable Save TIFFs to run a recorded capture.');
                }

                const confirmed = await confirmCaptureStart(saved, primary);
                if (!confirmed) {
                    status.textContent = 'Acquisition settings saved';
                    return;
                }

                await capture.start(saved, draft.start);
            }
        } catch (error) {
            if (!saved) {
                status.textContent = previousStatus;
                await showError('Acquisition settings could not be saved', error, trigger);
            } else if (trigger === apply) {
                status.textContent = 'Project saved. Send failed.';
                await showError(status.textContent, error, trigger);
            } else {
                await showError('Capture setup failed', error, trigger);
            }
        } finally {
            setSavingAcquisition(false);
        }
    }

    function markEdited() {
        acquisitionEdited = true;
        status.textContent = 'Unsaved acquisition settings';
        syncCaptureControls();
    }

    form.addEventListener('input', markEdited);
    form.addEventListener('submit', function preventImplicitCapture(event) {
        event.preventDefault();
    });
    save.addEventListener('click', function saveSettings() {
        return saveAcquisition(save);
    });
    apply.addEventListener('click', function sendSettings() {
        return saveAcquisition(apply);
    });

    syncCaptureControls();

    function clear() {
        capture.select(null);
        acquisitionProject = undefined;
    }

    function render(next, {changed, reloadAcquisition}) {
        const diode = next.assignedLaser?.kind === 'diode';
        const energy = acquisitionNumbers.pulseEnergyPercent;
        const duration = acquisitionNumbers.diodePulseDurationUs;
        energy.disabled = diode;
        energy.closest('label').hidden = diode;
        duration.disabled = !diode;
        duration.closest('label').hidden = !diode;

        if (changed) {
            capture.select(next.project);
        }

        const acquisitionChanged = JSON.stringify(acquisitionProject?.acquisition)
            !== JSON.stringify(next.project.acquisition);
        const restore = changed || reloadAcquisition || (!acquisitionEdited && acquisitionChanged);
        if (restore) {
            restoreAcquisition(next.project.acquisition);
            acquisitionEdited = false;
        } else {
            syncCaptureControls();
        }

        if (restore || !acquisitionChanged) {
            acquisitionProject = next.project;
        }
    }

    return {
        clear,
        render,
        markEdited,
        isEdited() {
            return acquisitionEdited;
        },
        isSaving() {
            return savingAcquisition;
        },
        setProject(project) {
            acquisitionProject = project;
        }
    };
}
