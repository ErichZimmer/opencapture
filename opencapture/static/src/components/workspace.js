import {autoscaleImages, setAutoscaleImages} from '../preferences.js';
import {createAcquisitionForm} from './acquisition-form.js';
import {findDevice, renderDevices} from './device-cards.js';
import {showError} from './dialog.js';
import {createImageViewer} from './image-viewer.js';
import {bindWorkspaceMenus} from './menus.js';
import {renderDeviceFiles, renderTree} from './project-tree.js';

export function mountWorkspace(element, actions) {
    const layout = element.querySelector('.ws-layout');
    const nav = element.querySelector('.ws-menubar');
    const tree = element.querySelector('#project-tree');
    const devices = element.querySelector('#assigned-devices');
    const form = document.querySelector('#sample-capture');
    const frameLabel = nav.querySelector('[data-command="frame-label"]');
    const autoscaleOption = nav.querySelector('[data-command="autoscale-images"]');
    const continueOnFault = nav.querySelector('[data-command="continue-on-frame-fault"]');
    const keepIncomplete = nav.querySelector('[data-command="keep-incomplete-capture"]');
    const status = element.querySelector('#workspace-status');
    const panelToggle = element.querySelector('.ws-project-toggle');

    let snapshot = null;
    let captureRunning = false;
    let folders;

    const viewer = createImageViewer(element, tree);

    function resetImage() {
        viewer.reset(Boolean(snapshot));
    }

    function defaultWorkspaceStatus() {
        if (!snapshot) {
            return 'No project open';
        }
        if (captureRunning) {
            return 'Online - Running';
        }
        return acquisitionForm.isEdited() ? 'Unsaved acquisition settings' : 'Online - Idle';
    }

    function handleCaptureState(running) {
        const wasRunning = captureRunning;
        captureRunning = running;
        if (!snapshot) {
            return;
        }
        if (running) {
            status.textContent = 'Online - Running';
        } else if (wasRunning || status.textContent === 'Online - Running') {
            status.textContent = defaultWorkspaceStatus();
        }
    }

    const acquisitionForm = createAcquisitionForm({
        element,
        form,
        continueOnFault,
        keepIncomplete,
        status,
        actions,
        getSnapshot() {
            return snapshot;
        },
        onRefreshImages() {
            return folders?.images();
        },
        onCaptureState: handleCaptureState
    });

    function applyPreferences(preferences) {
        const nextShowFilename = Boolean(preferences?.showFrameFilename);
        const nextAutoscale = Boolean(preferences?.autoscaleImages);
        const autoscaleChanged = nextAutoscale !== autoscaleImages();

        viewer.setShowFilename(nextShowFilename);
        frameLabel.setAttribute('aria-checked', String(nextShowFilename));

        setAutoscaleImages(nextAutoscale);
        autoscaleOption.setAttribute('aria-checked', String(nextAutoscale));

        if (autoscaleChanged) {
            viewer.reloadSelected();
        }
    }

    async function activate(command, trigger) {
        if (command === 'frame-label') {
            const previous = viewer.getShowFilename();
            const nextValue = !previous;
            viewer.setShowFilename(nextValue);
            frameLabel.setAttribute('aria-checked', String(nextValue));

            if (snapshot && actions.savePreferences) {
                try {
                    await actions.savePreferences({showFrameFilename: nextValue});
                } catch (error) {
                    viewer.setShowFilename(previous);
                    frameLabel.setAttribute('aria-checked', String(previous));
                    await showError('Preferences could not be saved', error, trigger);
                }
            }

            return;
        }

        if (command === 'autoscale-images') {
            const previous = autoscaleImages();
            const enabled = setAutoscaleImages(!previous);
            autoscaleOption.setAttribute('aria-checked', String(enabled));
            viewer.reloadSelected();

            if (snapshot && actions.savePreferences) {
                try {
                    await actions.savePreferences({autoscaleImages: enabled});
                } catch (error) {
                    setAutoscaleImages(previous);
                    autoscaleOption.setAttribute('aria-checked', String(previous));
                    viewer.reloadSelected();
                    await showError('Preferences could not be saved', error, trigger);
                }
            }

            return;
        }

        if (command === 'continue-on-frame-fault' || command === 'keep-incomplete-capture') {
            const option = command === 'keep-incomplete-capture'
                ? keepIncomplete
                : continueOnFault;
            const previous = option.getAttribute('aria-checked') === 'true';
            const nextValue = !previous;
            option.setAttribute('aria-checked', String(nextValue));

            if (snapshot && actions.saveAcquisitionPreference) {
                const patch = command === 'keep-incomplete-capture'
                    ? {keepIncompleteCapture: nextValue}
                    : {onOvertrigger: nextValue ? 'continue' : 'stop'};

                try {
                    const savedProject = await actions.saveAcquisitionPreference(patch);
                    if (savedProject) {
                        acquisitionForm.setProject(savedProject);
                    }
                } catch (error) {
                    option.setAttribute('aria-checked', String(previous));
                    await showError('Preferences could not be saved', error, trigger);
                }
            } else {
                acquisitionForm.markEdited();
            }

            return;
        }

        const changed = await actions.open(command, trigger);
        if (command === 'calibration') {
            const selected = tree.dataset.selectedImage;
            if (changed && selected && new URL(selected).searchParams.get('path')?.startsWith('calibration/')) {
                resetImage();
            }

            await folders?.calibration();
            await folders?.history();
        }
    }

    bindWorkspaceMenus(nav, activate);
    layout.addEventListener(
        'click',
        function activateWorkspaceControl(event) {
            const button = event.target.closest('button');
            if (!button) {
                return;
            }

            if (button.dataset.command) {
                activate(button.dataset.command, button);
            } else if (button.dataset.image) {
                void viewer.select(button);
            } else if (button === panelToggle) {
                const open = layout.classList.toggle('is-panel-open');
                panelToggle.setAttribute('aria-expanded', String(open));

                if (open) {
                    tree.querySelector('summary')?.focus();
                }
            }
        }
    );

    return function renderWorkspace(next, reloadAcquisition = false) {
        const saving = acquisitionForm.isSaving();
        layout.inert = false;
        form.inert = !next;
        continueOnFault.disabled = !next || saving;
        keepIncomplete.disabled = !next || saving;

        if (!next) {
            acquisitionForm.clear();
            snapshot = null;
            folders = undefined;
            applyPreferences(null);

            tree.replaceChildren();
            devices.replaceChildren();
            resetImage();
            status.textContent = 'No project open';
            status.parentElement.classList.remove('is-loaded');
            return;
        }

        const changed = snapshot?.project.id !== next.project.id || snapshot?.projectPath !== next.projectPath;
        const renamed = snapshot?.project.name !== next.project.name;
        snapshot = next;
        applyPreferences(next.project.preferences);

        if (changed) {
            resetImage();
        }

        acquisitionForm.render(next, {changed, reloadAcquisition});

        if (changed) {
            folders = renderTree(tree, next.project, resetImage);
        } else if (renamed) {
            tree.querySelector('summary span').textContent = next.project.name;
        }

        const synchronizer = findDevice(next.opensync.devices, next.project.synchronizer.deviceId);
        renderDeviceFiles(tree.querySelector('.ws-device-files'), next.project.cameras, synchronizer);
        renderDevices(devices, next.project.cameras, next.opensync.cameraDevices, synchronizer);

        status.textContent = defaultWorkspaceStatus();
        status.parentElement.classList.add('is-loaded');
    };
}
