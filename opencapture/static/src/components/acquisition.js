import {request} from '../api.js';
import {button, element} from './controls.js';
import {createDialog, showError} from './dialog.js';

export function capturePath(project) {
    return '/api/projects/' + encodeURIComponent(project.id) + '/capture';
}

export function progressText(run) {
    const state = run.outcome ?? run.state;
    if (run.samples === undefined) {
        return [state, ...(run.faults ?? [])].join(' · ');
    }

    const count = run.completed_samples + '/' + run.samples + ' samples';
    const status = run.device_status ?? '';
    const saved = run.cameras.reduce(
        function countSaved(total, camera) {
            return total + camera.saved;
        },
        0
    );

    let storage = saved + ' TIFFs saved';
    if (run.buffered_frames > 0) {
        storage = run.buffered_frames + ' frames in RAM';
    } else if (run.discarded_frames > 0) {
        storage = run.discarded_frames + ' frames discarded';
    }
    return [state, count, storage, status, ...run.faults, run.preview_error]
        .filter(Boolean).join(' · ');
}

export async function showPiv(trigger) {
    const dialog = await createDialog('PIV Images', 'piv', trigger);
    const form = document.querySelector('#sample-capture');
    const monitor = document.querySelector('#capture-monitor');
    const status = document.querySelector('.ws-status');
    const storage = form.parentElement;
    const viewer = monitor.parentElement;
    const header = status.parentElement;

    // Keep the bound controls and polling alive across window dismissals.
    function restoreWorkspace() {
        storage.append(form);
        viewer.append(monitor);
        header.append(status);
    }

    dialog.host.addEventListener('modal-closed', restoreWorkspace, {once: true});
    dialog.body.append(form, monitor);
    dialog.footer.append(status, button('Close', dialog.close));
    try {
        await dialog.show(form.elements.spacing);
    } catch (error) {
        restoreWorkspace();
        throw error;
    }
}

export function bindCapture(
    element,
    primary,
    saveAcquisition,
    refreshSavedImages,
    onStateChange
) {
    const panel = element.querySelector('#capture-progress');
    const state = element.querySelector('#capture-state');
    const stop = element.querySelector('#capture-stop');
    let project;
    let active;
    let timer;
    let generation = 0;
    let stopError = '';

    function draw(run, requestingStop = false) {
        if (active?.run_id !== run?.run_id) {
            stopError = '';
        }

        active = run;
        const running = Boolean(run && run.state !== 'Finalized');
        const draining = running && (run.stop_requested || run.state === 'Draining');
        const stopping = requestingStop || draining;

        panel.hidden = !running;
        stop.hidden = !running;
        stop.disabled = Boolean(stopping);
        stop.textContent = stopping ? 'Stopping…' : 'Stop Capture';

        primary.textContent = stop.hidden ? 'Start Capture' : stop.textContent;
        primary.title = stop.hidden
            ? 'Save project settings and start a finite capture with Save TIFFs selected'
            : stop.textContent;
        primary.disabled = stop.hidden ? false : stop.disabled;
        onStateChange?.(running);
        if (!running) {
            state.textContent = '';
            return;
        }

        state.textContent = [stopping && 'Stopping', progressText(run), stopError]
            .filter(Boolean).join(' · ');
    }

    async function restore() {
        const version = generation;
        const path = capturePath(project);
        const token = sessionStorage.getItem(path);
        clearTimeout(timer);

        try {
            const latest = await request(path + '/current');
            if (version !== generation) {
                return;
            }

            let run = latest.run;
            if (token && run?.run_id !== token) {
                run = await request(path + '/' + token);
                if (version !== generation) {
                    return;
                }
            }

            if (token && run?.state === 'Finalized') {
                sessionStorage.removeItem(path);
                void refreshSavedImages();
            }

            draw(run);
            if (token && run?.run_id === token && run.outcome === 'failure' && run.state === 'Finalized') {
                await showError('Capture failed', run.faults.join('\n'), primary);
            }
            if (run && run.state !== 'Finalized') {
                timer = setTimeout(restore, 250);
            }
        } catch (error) {
            if (version === generation) {
                const awaiting = token && error.status === 404;
                if (active) {
                    draw(active);
                }

                if (!awaiting && (token || (active && active.state !== 'Finalized'))) {
                    panel.hidden = false;
                    state.textContent = [active && state.textContent, error.message]
                        .filter(Boolean).join(' · ');
                }

                timer = setTimeout(restore, 500);
            }
        }
    }

    async function stopCapture(event) {
        if (stop.hidden || stop.disabled) {
            return;
        }

        const trigger = event.currentTarget;
        const token = active.run_id;
        const version = ++generation;
        clearTimeout(timer);
        stopError = '';
        draw(active, true);

        try {
            const run = await request(capturePath(project) + '/' + token + '/stop', 'POST', {});
            if (version !== generation) {
                return;
            }

            if (run?.run_id !== token) {
                throw new Error('The capture host did not confirm the run ID.');
            }

            draw(run);
            await restore();
        } catch (error) {
            if (version === generation) {
                stopError = error.message;
                draw(active);
                void restore();
                await showError('Capture stop could not be confirmed', error, trigger);
            }
        }
    }

    // A save or status poll can change the action or run before release.
    for (const control of [primary, stop]) {
        let pointerPress;
        let spacePress;

        function selectedAction() {
            return {
                action: control.textContent,
                runId: active?.run_id
            };
        }

        function matchesAction(press) {
            return press?.action === control.textContent && press.runId === active?.run_id;
        }

        control.addEventListener('pointerdown', function rememberPointer(event) {
            pointerPress = {
                ...selectedAction(),
                pointerId: event.pointerId
            };
        });

        control.addEventListener('keydown', function guardCaptureKey(event) {
            if (event.key === ' ' && !event.repeat) {
                spacePress = selectedAction();
            } else if (event.key === 'Enter' && event.repeat) {
                event.preventDefault();
            }
        });

        control.addEventListener('blur', function cancelSpace() {
            spacePress = null;
        });

        control.addEventListener('keyup', function checkSpaceRelease(event) {
            if (event.key !== ' ') {
                return;
            }

            const selected = spacePress;
            spacePress = null;
            if (!matchesAction(selected)) {
                event.preventDefault();
            }
        });

        control.addEventListener('click', function actOnCapture(event) {
            if (event.detail > 0 || event.pointerType) {
                const selected = pointerPress;
                pointerPress = null;
                if (
                    !matchesAction(selected)
                    || (event.pointerId !== undefined && event.pointerId !== selected.pointerId)
                ) {
                    return;
                }
            }

            if (!stop.hidden) {
                return stopCapture(event);
            }

            // Keyboard activation can stop a run but must never start one.
            if (control === primary && event.detail === 1 && !primary.disabled) {
                return saveAcquisition(primary);
            }
        });
    }

    return {
        select: function selectProject(next) {
            generation++;
            project = next;
            if (!next) {
                clearTimeout(timer);
                draw(null);
                return;
            }

            const token = sessionStorage.getItem(capturePath(next));
            draw(token ? {run_id: token, state: 'Awaiting capture host'} : null);
            // On reload the remembered UUID may belong to a delayed POST.
            primary.disabled = true;
            stop.disabled = Boolean(token);
            void restore();
        },
        start: async function startCapture(next, startMode) {
            generation++;
            const version = generation;
            const path = capturePath(next);
            const token = crypto.randomUUID();
            sessionStorage.setItem(path, token);
            draw({run_id: token, state: 'Awaiting capture host'});

            try {
                const run = await request(
                    capturePath(next) + '/' + token,
                    'POST',
                    {start: startMode}
                );
                if (run?.run_id !== token) {
                    throw new Error('The capture host did not confirm the run ID.');
                }
            } catch (error) {
                const rejected = !error.cause && [404, 409, 422].includes(error.status);
                if (rejected && sessionStorage.getItem(path) === token) {
                    sessionStorage.removeItem(path);
                }
                throw error;
            } finally {
                if (generation === version) {
                    await restore();
                }
            }
        }
    };
}

export async function showApply(project, start, trigger) {
    const result = await request(
        capturePath(project) + '/apply',
        'POST',
        {start}
    );
    const title = result.ready ? 'Synchronizer settings' : 'Project saved. Send failed.';
    const dialog = await createDialog(title, 'message', trigger);
    dialog.body.append(element('p', 'oc-message', result.ready ? 'Timing sent to synchronizer' : result.error));

    if (result.illumination) {
        dialog.body.append(element('p', 'oc-message', result.illumination));
    }

    const lines = [];
    for (const row of result.commands) {
        if (row.warning) {
            dialog.body.append(element('p', 'oc-message', row.warning));
        }

        lines.push(row.request ?? row.command);

        for (const raw of row.raw) {
            lines.push('← ' + raw);
        }

        if (row.error) {
            lines.push(row.error);
        }
        lines.push('');
    }

    if (lines.length) {
        dialog.body.append(element('pre', 'oc-command-log', lines.join('\n')));
    }

    const close = button('Close', dialog.close);
    dialog.footer.append(close);
    await dialog.show(close);
    return result.ready;
}

const MODE_LABELS = {
    double_exposure_ab: 'Double Exposure',
    single_exposure: 'Single Exposure',
    autocorrelation: 'Autocorrelation'
};

function formatRamGb(bytes) {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes)) {
        return 'Unavailable';
    }

    const gb = bytes / (1024 ** 3);
    const digits = gb === 0 || gb >= 0.01 ? 2 : 4;
    return gb.toFixed(digits) + ' GB';
}

export async function confirmCaptureStart(project, trigger) {
    const summary = await request(capturePath(project) + '/summary');
    const dialog = await createDialog('Start PIV capture', 'message', trigger);

    const modeLabel = MODE_LABELS[summary.mode] ?? summary.mode;
    const isPairs = summary.frames_per_sample > 1;
    const unit = isPairs
        ? (summary.samples === 1 ? 'pair' : 'pairs')
        : (summary.samples === 1 ? 'image' : 'images');
    const imageSummary = summary.samples + ' ' + unit;

    const lines = [
        'Acquisition mode: ' + modeLabel,
        'Cameras: ' + summary.camera_count,
        'Images: ' + imageSummary,
        'Expected RAM usage: ' + formatRamGb(summary.expected_ram_bytes)
    ];

    for (const line of lines) {
        dialog.body.append(element('p', 'oc-message', line));
    }

    let confirmed = false;
    const cancel = button('Cancel', dialog.close);
    const accept = button(
        'OK',
        function confirmStart() {
            confirmed = true;
            dialog.close();
        },
        'oc-button oc-primary'
    );

    dialog.footer.append(cancel, accept);
    await dialog.showUntilClosed(accept);
    return confirmed;
}
