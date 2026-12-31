import {request} from '../api.js';
import {showError} from './dialog.js';
import {element as htmlElement, icon} from './controls.js';

function treeFolder(list, title, expanded) {
    const folder = document.createElement('details');
    folder.open = expanded;

    const summary = document.createElement('summary');
    const label = htmlElement('span', '', title);
    summary.append(icon('right', 'ws-twisty'), icon('folder', 'ws-folder-icon'), label);

    const children = htmlElement('div', 'ws-tree-children');
    folder.append(summary, children);
    list.append(folder);
    return children;
}

function treeFile(list, label, command) {
    const button = htmlElement('button', 'ws-tree-file');
    button.type = 'button';
    if (command) {
        button.dataset.command = command;
    }

    const name = htmlElement('span', '', label);
    button.append(icon('file'), name);
    list.append(button);
    return button;
}

export function renderDeviceFiles(list, cameras, synchronizer) {
    const existing = new Map();
    for (const item of list.children) {
        existing.set(item.dataset.entry, item);
    }

    const files = [];

    function addFile(key, label, command, title) {
        const item = existing.get(key) ?? treeFile(list, label, command);
        item.dataset.entry = key;
        item.querySelector('span').textContent = label;
        item.title = title;
        files.push(item);
    }

    for (const {slot} of cameras) {
        addFile(slot, `${slot}.json`, 'roi', `Open Camera Parameters for ${slot}`);
    }

    if (synchronizer) {
        const name = synchronizer.name.trim() || 'Synchronizer';
        addFile('synchronizer', `${name.toLowerCase()}.json`, 'synchronizer', `View the assignment for ${name}`);
    }

    list.replaceChildren(...files);
}

function readFolderOnOpen(list, id, path, clearImage) {
    const folder = list.parentElement;
    const contents = htmlElement('div', 'ws-disk-files');
    list.append(contents);

    let subfolders = new Map();
    let version = 0;

    async function readFolder() {
        const current = ++version;
        if (!folder.open || !folder.isConnected) {
            return;
        }

        try {
            const base = '/api/projects/' + encodeURIComponent(id);
            const data = await request(base + '/files?path=' + encodeURIComponent(path));
            if (current !== version || !folder.isConnected) {
                return;
            }

            const children = document.createDocumentFragment();
            const selected = folder.closest('#project-tree').dataset.selectedImage;
            const hadSelection = contents.querySelector('[aria-current="true"]');
            const nextFolders = new Map();

            for (const entry of data.entries) {
                const relative = path + '/' + entry.name;
                if (entry.directory) {
                    let child = subfolders.get(entry.name);
                    if (child) {
                        if (child.folder.open) {
                            void child.refresh();
                        }

                        children.append(child.folder);
                    } else {
                        const list = treeFolder(children, entry.name, false);
                        child = {
                            folder: list.parentElement,
                            refresh: readFolderOnOpen(list, id, relative, clearImage)
                        };
                    }

                    nextFolders.set(entry.name, child);
                    continue;
                }

                const source = entry.view ?? base + '/file?path=' + encodeURIComponent(relative);
                const original = new URL(source, document.baseURI);
                original.searchParams.delete('view');

                const button = treeFile(children, entry.name);
                button.dataset.image = original.href;
                if (original.href === selected) {
                    button.setAttribute('aria-current', 'true');
                }
            }

            if (!children.childElementCount) {
                children.append(htmlElement('small', 'ws-tree-empty', 'Empty folder'));
            }

            contents.replaceChildren(children);
            subfolders = nextFolders;

            if (hadSelection && !contents.querySelector('[aria-current="true"]')) {
                clearImage();
            }
        } catch (error) {
            if (folder.isConnected && current === version) {
                await showError('Folder could not be opened', error);
            }
        }
    }

    folder.addEventListener('toggle', readFolder);
    return readFolder;
}

export function renderTree(container, project, clearImage) {
    container.replaceChildren();
    const contents = treeFolder(container, project.name, true);
    const frames = treeFolder(contents, 'images', true);
    const refreshImages = readFolderOnOpen(frames, project.id, 'images', clearImage);

    const calibration = treeFolder(contents, 'calibration', false);
    const openCalibration = htmlElement('button', 'ws-tree-file', 'Capture Calibration Images');
    openCalibration.type = 'button';
    openCalibration.dataset.command = 'calibration';
    calibration.append(openCalibration);
    const refreshCalibration = readFolderOnOpen(calibration, project.id, 'calibration', clearImage);

    const history = treeFolder(contents, 'calibration_history', false);
    const refreshHistory = readFolderOnOpen(history, project.id, 'calibration_history', clearImage);

    const devices = treeFolder(contents, 'devices', true);
    devices.classList.add('ws-device-files');
    treeFile(contents, 'project.json', 'settings');
    treeFile(contents, 'notes.md', 'notes').title = 'Edit the notes stored in project.json';

    return {
        images: refreshImages,
        calibration: refreshCalibration,
        history: refreshHistory
    };
}
