import {createProject, listProjects, readProject, request, saveProjectSection} from './api.js';
import {mountWorkspace} from './components/workspace.js';
import {showRegion} from './components/region.js';
import {showCameras, showSynchronizer} from './components/assignments.js';
import {button, element} from './components/controls.js';
import {createDialog, showError} from './components/dialog.js';
import {chooseDirectory} from './components/folders.js';
import {showProjectEditor} from './components/projects.js';
import {showRemoveProjects} from './components/remove-projects.js';
import {showProfiles} from './components/profiles.js';
import {loadAdapterLibrary, showAdapterLibrary, showDeviceDiscovery} from './components/adapters.js';
import {showPiv} from './components/acquisition.js';
import {showCalibration} from './components/calibration.js';

let library;
let snapshot;
let opening = false;
let stateWrite = Promise.resolve();

const workspaceElement = document.querySelector('#workspace');
workspaceElement.inert = true;
const render = mountWorkspace(
    workspaceElement,
    {
        open: openDialog,
        saveAcquisition,
        savePreferences,
        saveAcquisitionPreference
    }
);

const adapterMenu = document.querySelector('#menu-adapters');
adapterMenu.addEventListener('workspace-menu-opened', refreshAdapterMenu);

async function refreshAdapterMenu() {
    try {
        await loadAdapterLibrary();
    } catch (error) {
        console.error('The adapter menu could not be loaded.', error);
    }
}

function displayProject(workspace, reloadAcquisition = false) {
    render(workspace, reloadAcquisition);
    snapshot = workspace;

    const url = new URL(window.location.href);
    if (workspace) {
        url.searchParams.set('project', workspace.project.id);
        document.title = `${workspace.project.name} · OpenCapture`;
    } else {
        url.searchParams.delete('project');
        document.title = 'OpenCapture';
    }

    history.replaceState(null, '', url);
}

async function selectProject(id) {
    const workspace = await readProject(id);
    displayProject(workspace);
}

function queueProjectUpdate(section, buildDraft) {
    const task = stateWrite.catch(function ignorePrevious() {
        // A prior failed write should not block subsequent saves.
    }).then(async function persistSection() {
        if (!snapshot) {
            return null;
        }

        const draft = typeof buildDraft === 'function' ? buildDraft(snapshot.project) : buildDraft;
        const saved = await saveProjectSection(
            snapshot.project,
            section,
            draft,
            snapshot.profileRevision
        );
        displayProject(saved);
        return saved.project;
    });

    stateWrite = task;
    return task;
}

function savePreferences(preferences) {
    return queueProjectUpdate('preferences', preferences);
}

function saveAcquisitionPreference(patch) {
    return queueProjectUpdate('acquisition', function mergePreference(project) {
        return {
            ...project.acquisition,
            ...patch
        };
    });
}

function saveCalibration(calibration) {
    return queueProjectUpdate('calibration', calibration);
}

async function saveAcquisition(project, acquisition) {
    if (opening) {
        throw new Error('Finish opening the current project window, then save the acquisition settings.');
    }

    opening = true;
    try {
        await stateWrite.catch(function ignorePrevious() {
            // Wait for any in-flight preference write before saving.
        });
        const target = snapshot?.project?.id === project.id ? snapshot.project : project;
        const saved = await saveProjectSection(target, 'acquisition', acquisition);
        displayProject(saved, true);
        return saved.project;
    } finally {
        opening = false;
    }
}

async function showAbout(trigger) {
    const dialog = await createDialog('About OpenCapture', 'message', trigger);
    const description = 'OpenCapture is the acquisition workspace for OpenPIV. '
        + 'Set up projects, reusable equipment profiles, and capture-host device assignments.';
    dialog.body.append(element('p', 'oc-message', description));

    const close = button('Close', dialog.close, 'oc-button oc-primary');
    dialog.footer.append(close);
    await dialog.show(close);
}

async function openDialog(name, trigger) {
    if (opening) {
        return;
    }

    opening = true;
    try {
        if (name === 'about') {
            await showAbout(trigger);
            return;
        }

        if (name === 'manage-adapters' || name.startsWith('edit-adapter:')) {
            const [, identifier] = name.split(':');
            await showAdapterLibrary(trigger, identifier);
            return;
        }

        if (name === 'device-discovery') {
            await showDeviceDiscovery(trigger);
            return;
        }

        if (name === 'remove-projects') {
            await showRemoveProjects(trigger, function updateWorkspace(removed) {
                if (snapshot && removed.includes(snapshot.project.id)) {
                    displayProject(null);
                }
            });
            return;
        }

        if (name === 'load') {
            const path = await chooseDirectory('load');
            if (path) {
                const workspace = await request('/api/projects/open', 'POST', {path});
                displayProject(workspace, true);
            }

            return;
        }

        if (name === 'create' || !library) {
            library = await listProjects();
        }

        if (name === 'create') {
            const creationId = crypto.randomUUID();
            await showProjectEditor(
                null,
                library.root,
                async function create(properties) {
                    const request = {
                        ...properties,
                        creationId
                    };
                    const saved = await createProject(request);
                    displayProject(saved);
                },
                trigger
            );
            return;
        }

        if (name.endsWith('-profiles')) {
            const profiles = await request('/api/profiles');
            await showProfiles(name, profiles, snapshot?.project, async function commitProfile(category, id, profile, revision) {
                const path = '/api/profiles/' + encodeURIComponent(category) + '/' + encodeURIComponent(id);
                if (profile === null) {
                    await request(path, 'DELETE', {revision});
                } else {
                    await request(path, 'PUT', {revision, profile});
                }

                if (snapshot) {
                    displayProject(await readProject(snapshot.project.id));
                }
            }, trigger);
            return;
        }

        if (!snapshot) {
            throw new Error('Open a project from the Projects menu first.');
        }

        if (name === 'timing') {
            const {showTiming} = await import('./components/timing.js');
            await showTiming(snapshot.project.id, trigger);
            return;
        }

        await stateWrite.catch(function ignorePrevious() {
            // Ensure queued preference writes land before reloading the project.
        });

        const devicePath = '/api/projects/' + encodeURIComponent(snapshot.project.id) + '/devices';
        const assigning = name === 'cameras' || name === 'synchronizer';
        const slot = trigger?.dataset.entry;
        const previous = snapshot;
        const folderSummary = trigger?.closest('#project-tree details')?.querySelector('summary');
        let current = assigning ? await request(devicePath) : await readProject(snapshot.project.id);
        displayProject(current);

        if (!trigger?.isConnected && folderSummary?.isConnected) {
            trigger = folderSummary;
        }

        async function refreshDevices() {
            const latest = await request('/api/projects/' + encodeURIComponent(current.project.id) + '/devices');
            current = latest;
            displayProject(latest);
            return latest;
        }

        async function save(section, draft, selectedIdentities) {
            const saved = await saveProjectSection(
                current.project,
                section,
                draft,
                current.profileRevision,
                selectedIdentities
            );
            current = saved;
            displayProject(saved);
        }

        if (name === 'settings' || name === 'notes') {
            await showProjectEditor(
                current.project,
                {...library.root, projectPath: current.projectPath},
                async function saveSettings(settings) {
                    await save('settings', settings);
                },
                trigger,
                name === 'notes'
            );
        } else if (name === 'piv') {
            await showPiv(trigger);
        } else if (name === 'calibration') {
            return await showCalibration(current.project, saveCalibration, trigger);
        } else if (name === 'roi') {
            if (previous.project.revision !== current.project.revision) {
                throw new Error('The project changed. Select the camera again.');
            }
            await showRegion(current, slot, save, trigger);
        } else if (name === 'cameras') {
            await showCameras(current, save, trigger, refreshDevices);
        } else if (name === 'synchronizer') {
            await showSynchronizer(current, save, trigger, refreshDevices);
        }
    } catch (error) {
        const title = name === 'load' ? 'Project could not be opened' : 'Window could not be opened';
        await showError(title, error, trigger);
    } finally {
        opening = false;
    }
}

async function start() {
    library = await listProjects();

    const requested = new URL(window.location.href).searchParams.get('project');
    const initial = requested ?? library.defaultId;
    if (initial) {
        await selectProject(initial);
    } else {
        render(null);
    }
}

start().catch(
    async function startupFailed(error) {
        render(null);
        await showError('Project could not be opened', error);
    }
).finally(
    function enableProjectMenus() {
        workspaceElement.inert = false;
    }
);
