import {request} from '../api.js';
import {captureLabel, confirmAction, createGroupList} from './calibration-groups.js';
import {createCalibrationPreview} from './calibration-preview.js';
import {createCalibrationSettings} from './calibration-settings.js';
import {button, element} from './controls.js';
import {createDialog, showError} from './dialog.js';

export async function showCalibration(project, saveCalibration, trigger) {
    const projectId = typeof project === 'string' ? project : project.id;
    const initialCalibration = typeof project === 'string' ? {} : (project.calibration ?? {});

    const dialog = await createDialog('Capture Calibration Images', 'calibration', trigger);
    dialog.host.configure({dismissible: false});
    dialog.body.append(document.querySelector('#calibration-window').content.cloneNode(true));

    const utility = '/api/projects/' + encodeURIComponent(projectId) + '/calibration/';
    const base = utility + crypto.randomUUID();
    const saved = utility + 'saved';

    const groups = dialog.body.querySelector('.cal-groups');
    const softwareTrigger = dialog.body.querySelector('[data-action="software-trigger"]');
    const remove = dialog.body.querySelector('[data-action="remove"]');

    const status = element('span', 'cal-status', 'Opening…');
    status.setAttribute('role', 'status');

    let snapshot;
    let savedGroups = [];
    let selected = null;
    let reviewingSaved = false;
    let offline = false;
    let replaced = false;
    let version = 0;

    let closed = false;
    let busy = false;
    let reportedError = 0;

    let timer;
    let nextStatus = 0;
    let polling = false;

    function post(action, data = {}) {
        return request(base + '/' + action, 'POST', data);
    }

    function unload() {
        navigator.sendBeacon(base + '/close', new Blob(['{}'], {type: 'application/json'}));
    }

    function isStale(revision) {
        return revision !== version || closed;
    }

    const groupList = createGroupList(groups);
    const settings = createCalibrationSettings(dialog.body, initialCalibration, post, saveCalibration);
    const preview = createCalibrationPreview(dialog.body, {
        base,
        saved,
        bumpVersion() {
            version++;
        },
        isStale
    });
    const {timings, retain, z, units, camera} = settings.elements;

    function currentGroup() {
        const list = reviewingSaved ? savedGroups : snapshot.groups;
        return list.find(function matches(group) {
            return group.number === selected;
        });
    }

    function showCamera() {
        preview.showCamera(settings.getCameraSlot(), currentGroup(), snapshot);
    }

    function setCameraList() {
        settings.setCameraList(currentGroup(), snapshot);
        showCamera();
    }

    function updateSoftwareTrigger() {
        const assigned = snapshot?.cameras.some(settings.matchesCamera);
        softwareTrigger.disabled = busy || !assigned || snapshot.state !== 'idle';
    }

    function render() {
        const running = snapshot.state !== 'idle';
        settings.render(snapshot, running);

        updateSoftwareTrigger();
        remove.disabled = running || selected === null || reviewingSaved;
        save.disabled = running || !snapshot.groups.length;
        clear.disabled = save.disabled;
        start.disabled = running || !snapshot.canAcquire;
        stop.disabled = !running;
        fire.hidden = settings.getTiming() !== 'triggered';
        fire.disabled = snapshot.state !== 'triggered' || !snapshot.supportsTrigger;
        fire.title = snapshot.supportsTrigger ? '' : 'The connected firmware does not support *TRG.';

        status.textContent = {idle: 'Ready', timed: 'Acquiring', triggered: 'Armed', fault: 'Stop required'}[snapshot.state];
        if (snapshot.state === 'idle' && !snapshot.canAcquire) {
            status.textContent = 'Assign cameras and a synchronizer to start.';
        }

        if (offline) {
            status.textContent = 'Saved images only';
        }

        groupList.draw(snapshot.groups, savedGroups, selected, reviewingSaved);
    }

    async function run(action, focus) {
        if (busy || closed) {
            return;
        }

        busy = true;
        softwareTrigger.disabled = true;
        version++;
        dialog.body.inert = true;
        dialog.footer.inert = true;

        // Keep RAM captures alive while a modal suspends normal polling.
        const heartbeat = setInterval(
            async function keepSessionOpen() {
                if (!snapshot || offline || closed) {
                    return;
                }

                try {
                    await request(base);
                } catch (error) {
                    if (busy && !closed) {
                        status.textContent = error.message;
                    }
                }
            },
            30000
        );

        try {
            await action();
        } catch (error) {
            if (snapshot && !offline) {
                try {
                    const latest = await request(base);
                    if (latest.error === error.message) {
                        reportedError = latest.errorId;
                    }

                    snapshot = latest;
                } catch {
                    // Keep the last confirmed state if the host is unavailable.
                }

                render();
            }

            await showError('Calibration action failed', error, focus);
        } finally {
            clearInterval(heartbeat);
            busy = false;

            if (!closed) {
                updateSoftwareTrigger();
                dialog.body.inert = false;
                dialog.footer.inert = false;
                nextStatus = 0;
                focus?.focus({preventScroll: true});
            }
        }
    }

    async function poll() {
        if (closed || busy || !snapshot || polling) {
            return;
        }

        polling = true;
        const revision = version;

        try {
            const now = performance.now();
            if (!offline && now >= nextStatus) {
                const fresh = await request(base);
                if (isStale(revision)) {
                    return;
                }

                snapshot = fresh;
                nextStatus = now + (snapshot.state === 'idle' ? 3000 : 300);
                render();

                if (snapshot.errorId > reportedError) {
                    reportedError = snapshot.errorId;
                    throw new Error(snapshot.error);
                }
            }

            await preview.fetchFrame({
                now,
                revision,
                slot: settings.getCameraSlot(),
                group: currentGroup(),
                selected,
                reviewingSaved,
                snapshot,
                onSavedConflict: reviewSaved
            });
        } catch (error) {
            if (!isStale(revision)) {
                await run(async function report() {
                    throw error;
                });

                nextStatus = performance.now() + 2000;
                preview.setNextFrame(nextStatus);
            }
        } finally {
            polling = false;
        }
    }

    async function stopAcquisition() {
        snapshot = await post('stop');
        if (snapshot.state !== 'idle') {
            throw new Error('The capture host has not confirmed that acquisition stopped.');
        }

        if (selected === null && !preview.isPreviewLoaded()) {
            showCamera();
        }
    }

    function returnToPreview() {
        reviewingSaved = false;
        selected = null;
        setCameraList();
        render();
    }

    function reviewSaved(entries, previous = null) {
        savedGroups = entries;
        groupList.resetSignature();
        if (!savedGroups.length) {
            returnToPreview();
            return;
        }

        reviewingSaved = true;
        selected = previous;
        if (!currentGroup()) {
            selected = savedGroups[0].number;
        }

        setCameraList();
        render();
    }

    async function persistField(control) {
        const revision = version;
        try {
            const fresh = await settings.applySettings();
            if (!busy && !isStale(revision)) {
                snapshot = fresh;
                preview.setNextFrame(0);
            }
        } catch (error) {
            if (!busy && !closed) {
                await run(async function reportInvalidSetting() {
                    throw error;
                }, control);
            }
        }
    }

    retain.addEventListener('change', function toggleRetention() {
        const enabled = retain.checked;
        run(async function changeRetention() {
            snapshot = await post('retain', {retain: enabled});
            render();
        }, retain);
    });

    for (const radio of timings) {
        radio.addEventListener('change', function switchTiming() {
            run(async function changeTiming() {
                if (snapshot.state !== 'idle') {
                    await stopAcquisition();
                }

                settings.setTiming(radio.value);
                render();
            }, radio);
        });
    }

    camera.addEventListener('change', function selectCamera() {
        const group = currentGroup();
        if (group && !group.frames.some(settings.matchesCamera)) {
            returnToPreview();
            return;
        }

        showCamera();
        render();
    });

    z.addEventListener('change', function changeZ() {
        persistField(this);
    });
    units.addEventListener('change', function changeUnits() {
        persistField(this);
    });

    groups.addEventListener('click', function review(event) {
        const row = event.target.closest('button[data-number]');
        if (row) {
            run(async function reviewGroup() {
                if (snapshot.state !== 'idle') {
                    await stopAcquisition();
                }

                reviewingSaved = row.dataset.saved === 'true';
                selected = Number(row.dataset.number);
                setCameraList();
                render();
                groups.querySelector('[aria-pressed="true"]')?.focus();
            }, row);
        }
    });

    softwareTrigger.addEventListener('click', function previewSelectedCamera() {
        run(async function triggerPreview() {
            const revision = version;
            const slot = settings.getCameraSlot();
            await settings.persistCalibration();
            await preview.requestPreview({
                revision,
                slot,
                onReady: returnToPreview
            });
        }, softwareTrigger);
    });

    remove.addEventListener('click', function removeGroup() {
        run(async function removeConfirmed() {
            const prompt = 'Remove ' + captureLabel(selected).toLowerCase() + ' from all cameras?';
            if (await confirmAction('Remove', prompt, remove)) {
                snapshot = await post('remove', {number: selected});
                returnToPreview();
            }
        }, remove);
    });

    const clear = button('Clear…', function clearGroups() {
        run(async function discard() {
            if (await confirmAction('Clear', 'Discard all unsaved groups?', clear)) {
                snapshot = await post('clear');
                if (selected !== null && !reviewingSaved) {
                    returnToPreview();
                } else {
                    render();
                }
            }
        }, clear);
    });

    const save = button('Save', function saveGroups() {
        run(async function publish() {
            const prompt = 'Save all unsaved groups as TIFFs and archive any previous set?';
            if (await confirmAction('Save', prompt, save)) {
                await settings.persistCalibration();
                snapshot = await post('save');
                replaced = true;
                reviewSaved(snapshot.savedGroups);
            }
        }, save);
    });

    const start = button('Start', function startCapture() {
        run(async function begin() {
            const frequency = settings.readFrequency();
            await settings.applySettings();
            await settings.persistCalibration();
            snapshot = await post('start', {
                mode: settings.getTiming(),
                rate: frequency
            });
            returnToPreview();
        }, start);
    }, 'oc-button oc-primary');

    const stop = button('Stop', function stopCapture() {
        run(async function end() {
            await stopAcquisition();
            render();
        }, stop);
    });

    const fire = button('Trigger', function triggerGroup() {
        run(async function triggerFresh() {
            await settings.applySettings();
            await settings.persistCalibration();
            snapshot = await post('trigger');
            render();
        }, fire);
    });

    const exit = button('Exit', function exitWindow() {
        run(async function finish() {
            if (snapshot?.groups.length || (snapshot?.retain && snapshot.state !== 'idle')) {
                if (!await confirmAction('Exit', 'Exit and discard unsaved groups?', exit)) {
                    return;
                }
            }

            const result = await post('close');
            if (result.state !== 'closed') {
                throw new Error('The capture host has not confirmed that the utility closed.');
            }

            closed = true;
            clearInterval(timer);
            window.removeEventListener('pagehide', unload);
            preview.dispose();
            await dialog.close();
        }, exit);
    });

    dialog.host.querySelector('.oc-dialog-title').append(exit);
    dialog.footer.append(status, clear, save, start, fire, stop);
    dialog.host.shadowRoot.querySelector('dialog').addEventListener('cancel', function escape(event) {
        event.preventDefault();
        exit.click();
    });

    dialog.body.inert = true;
    dialog.footer.inert = true;
    const dismissed = new Promise(function waitForExit(resolve) {
        dialog.host.addEventListener('modal-closed', resolve, {once: true});
    });
    await dialog.show(exit);
    window.addEventListener('pagehide', unload);

    await run(async function openSession() {
        try {
            snapshot = await request(base, 'POST', {retain: retain.checked});
        } catch (error) {
            const files = await request(saved);
            if (!files.groups.length) {
                throw error;
            }

            offline = true;
            snapshot = {
                state: 'idle',
                groups: [],
                cameras: []
            };
            dialog.body.querySelector('.cal-settings').inert = true;
            reviewSaved(files.groups);
            await showError('Acquisition unavailable', error, exit);
            return;
        }

        if (settings.hasInitialPosition()) {
            snapshot = await settings.applySettings();
        }

        settings.setRateLimits(snapshot.rateLimits);
        reviewSaved(snapshot.savedGroups);
    }, exit);

    if (!snapshot) {
        clear.hidden = true;
        save.hidden = true;
        start.hidden = true;
        stop.hidden = true;
        fire.hidden = true;
        dialog.body.inert = true;
        status.textContent = 'Unable to open the calibration session.';
    }

    timer = setInterval(poll, 40);
    await poll();
    await dismissed;
    return replaced;
}
