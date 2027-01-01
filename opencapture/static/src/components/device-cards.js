import {element as htmlElement, icon} from './controls.js';

export function findDevice(records, id) {
    return records.find(
        function hasDeviceId(record) {
            return record.id === id;
        }
    );
}

export function fullRoiMaxRateHz(ws, captureMode) {
    if (!ws) {
        return null;
    }

    const limits = [];
    const paired = captureMode === 'double_exposure_ab';
    for (const camera of ws.project.cameras ?? []) {
        const profile = findDevice(ws.opensync.cameraProfiles, camera.profileId);
        const record = ws.cameraFiles?.[camera.slot];
        const depth = record?.bitDepth ?? profile?.bitDepths?.[0];
        const timing = profile?.timingByDepth?.[depth];
        if (!timing) {
            continue;
        }

        const rate = paired
            ? (profile.pivShutter ? timing.maxPivRateHz : (timing.maxFrameRateHz ? timing.maxFrameRateHz / 2 : null))
            : timing.maxFrameRateHz;
        if (rate) {
            limits.push(rate);
        }
    }

    const laserMax = ws.assignedLaser?.maxFrequencyHz ?? ws.assignedLaser?.fundamentalFrequencyHz;
    if (laserMax) {
        limits.push(laserMax);
    }

    return limits.length ? Math.min(...limits) : null;
}

function deviceCard(key, command, symbol, name, description) {
    const button = htmlElement('button', 'ws-device');
    button.type = 'button';
    button.dataset.deviceKey = key;
    button.dataset.command = command;

    const copy = htmlElement('span', 'ws-device-copy');
    const title = htmlElement('strong', '', name);
    const model = htmlElement('span', 'ws-device-model', description);
    copy.append(title, model);
    button.append(icon(symbol), copy);
    return button;
}

export function renderDevices(container, cameras, cameraDevices, synchronizer) {
    const cards = [];
    for (const assignment of cameras) {
        const device = findDevice(cameraDevices, assignment.deviceId);
        const card = deviceCard(assignment.slot, 'cameras', 'camera', assignment.slot, device.name);
        const meta = htmlElement('span', 'ws-device-meta');
        meta.append(`${device.connection} · `);

        const match = assignment.profileId === device.defaultProfileId;
        const status = htmlElement('span', 'ws-assigned', match ? 'Profile matched' : 'Profile assigned');
        meta.append(device.connected === false ? htmlElement('span', '', 'Offline') : status);
        card.querySelector('.ws-device-copy').append(meta);
        cards.push(card);
    }

    if (!cards.length) {
        cards.push(deviceCard('camera', 'cameras', 'camera', 'Assign cameras…', 'No cameras assigned'));
    }

    let description = 'No synchronizer assigned';
    if (synchronizer) {
        description = synchronizer.connected ? 'Connected' : 'Offline';
    }

    const title = synchronizer ? 'Synchronizer' : 'Assign synchronizer…';
    const syncCard = deviceCard('synchronizer', 'synchronizer', 'sync', title, description);
    if (synchronizer) {
        syncCard.title = `${synchronizer.name} · ${synchronizer.port}`;
    }

    cards.push(syncCard);

    // Keep the original button as the return-focus target when a dialog saves.
    const existing = new Map();
    for (const card of container.children) {
        existing.set(card.dataset.deviceKey, card);
    }

    const updated = [];
    for (const card of cards) {
        const previous = existing.get(card.dataset.deviceKey);
        if (previous) {
            previous.replaceChildren(...card.childNodes);
            previous.title = card.title;
            updated.push(previous);
        } else {
            updated.push(card);
        }
    }

    container.replaceChildren(...updated);
}
