import {request} from '../api.js';
import {applyAutoscaleParam} from '../preferences.js';
import {captureLabel} from './calibration-groups.js';

export function createCalibrationPreview(body, {base, saved, bumpVersion, isStale}) {
    const image = body.querySelector('[data-role="image"]');
    const imageStatus = body.querySelector('[data-role="image-status"]');
    const title = body.querySelector('[data-role="frame-title"]');
    const source = body.querySelector('[data-role="source"]');

    let loadedImage = '';
    let imageUrl;
    let nextFrame = 0;

    function invalidate() {
        bumpVersion();
        nextFrame = 0;
        loadedImage = '';
        URL.revokeObjectURL(imageUrl);
        imageUrl = undefined;
        image.hidden = true;
        image.removeAttribute('src');
        imageStatus.hidden = false;
    }

    function display(url) {
        URL.revokeObjectURL(imageUrl);
        imageUrl = url;
        image.src = imageUrl;
        image.hidden = false;
        imageStatus.hidden = true;
    }

    function showCamera(slot, group, snapshot) {
        const entries = group ? group.frames : snapshot.cameras;
        const entry = entries.find(function matchesSlot(item) {
            return item.slot === slot;
        });

        title.textContent = group ? captureLabel(group.number) : 'Preview';
        source.textContent = entry?.path?.split('/').pop() ?? snapshot.source;
        source.title = source.textContent;
        image.alt = group ? captureLabel(group.number) + ' from ' + slot : 'Calibration plate from ' + slot;
        imageStatus.textContent = entry ? 'Waiting for a frame' : 'No camera assigned';
        invalidate();

        if (entry && !group && snapshot.state === 'idle') {
            imageStatus.textContent = 'Click Software Trigger to preview this camera.';
        }
    }

    async function fetchFrame({now, revision, slot, group, selected, reviewingSaved, snapshot, onSavedConflict}) {
        const acquiring = snapshot.state === 'timed' || snapshot.state === 'triggered';
        if (!group && !acquiring) {
            return;
        }

        const key = String(selected) + '/' + slot;
        if (!slot || (group ? loadedImage === key : now < nextFrame)) {
            return;
        }

        const endpoint = reviewingSaved ? saved : base;
        const url = new URL(endpoint + '/frame/' + encodeURIComponent(slot), location.origin);
        applyAutoscaleParam(url);
        if (group) {
            url.searchParams.set('group', group.number);
        }

        if (reviewingSaved) {
            const frame = group.frames.find(function matchesSlot(entry) {
                return entry.slot === slot;
            });
            url.searchParams.set('path', frame.path);
            url.searchParams.set('setId', group.setId);
        }

        const response = await fetch(url, {cache: 'no-store'});
        if (isStale(revision)) {
            return;
        }

        if (reviewingSaved && response.status === 409) {
            const files = await request(saved);
            if (!isStale(revision)) {
                onSavedConflict(files.groups, selected);
            }
            return;
        }

        if (!response.ok) {
            const result = await response.json();
            throw new Error(result.error ?? 'Could not load the camera frame.');
        }

        const blob = response.status === 204 ? null : await response.blob();
        if (isStale(revision)) {
            return;
        }

        nextFrame = now + 250;

        if (blob) {
            display(URL.createObjectURL(blob));
            loadedImage = key;
        }
    }

    async function requestPreview({revision, slot, onReady}) {
        const requestUrl = applyAutoscaleParam(
            new URL(base + '/preview/' + encodeURIComponent(slot), location.origin)
        );
        const response = await fetch(
            requestUrl,
            {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: '{}',
                cache: 'no-store'
            }
        );
        if (!response.ok) {
            const result = await response.json();
            throw new Error(result.error ?? 'Could not preview the selected camera.');
        }

        const url = URL.createObjectURL(await response.blob());
        try {
            const frame = new Image();
            frame.src = url;
            await frame.decode();
            if (isStale(revision)) {
                return;
            }

            onReady();
            display(url);
            loadedImage = 'preview';
        } finally {
            if (url !== imageUrl) {
                URL.revokeObjectURL(url);
            }
        }
    }

    function setNextFrame(timestamp = 0) {
        nextFrame = timestamp;
    }

    function isPreviewLoaded() {
        return loadedImage === 'preview';
    }

    function dispose() {
        URL.revokeObjectURL(imageUrl);
    }

    return {
        showCamera,
        fetchFrame,
        requestPreview,
        setNextFrame,
        isPreviewLoaded,
        dispose
    };
}
