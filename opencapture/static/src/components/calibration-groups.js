import {button, element} from './controls.js';
import {createDialog} from './dialog.js';

export function captureLabel(number) {
    return 'Capture ' + String(number).padStart(5, '0');
}

export async function confirmAction(label, prompt, trigger) {
    const dialog = await createDialog(label + ' calibration images', 'message', trigger);
    const cancel = button('Cancel', dialog.close);
    let confirmed = false;
    const accept = button(
        label,
        function confirm() {
            confirmed = true;
            dialog.close();
        },
        label === 'Save' ? 'oc-button oc-primary' : 'oc-button oc-danger'
    );

    dialog.body.append(element('p', 'oc-message', prompt));
    dialog.footer.append(cancel, accept);
    await dialog.showUntilClosed(cancel);
    return confirmed;
}

export function createGroupList(container) {
    let signature = null;

    function appendGroups(list, entries, savedSet, selected, reviewingSaved) {
        list.append(element('strong', '', savedSet ? 'Saved' : 'Unsaved'));
        for (const group of entries) {
            const row = element('button', '', captureLabel(group.number));
            row.type = 'button';
            row.dataset.number = group.number;
            row.dataset.saved = String(savedSet);
            const active = reviewingSaved === savedSet && selected === group.number;
            row.setAttribute('aria-pressed', String(active));

            const details = [group.frames.map(function cameraSlot(frame) {
                return frame.slot;
            }).join(', ')];
            if (group.z !== null) {
                details.push('Z ' + group.z + ' ' + group.units);
            }

            row.append(element('small', '', details.join(' · ')));
            list.append(row);
        }

        if (!entries.length) {
            list.append(element('p', 'oc-empty', 'None'));
        }
    }

    function draw(unsavedGroups, savedGroups, selected, reviewingSaved) {
        const key = JSON.stringify([unsavedGroups.length, savedGroups.length, selected, reviewingSaved]);
        if (signature === key) {
            return;
        }

        signature = key;
        const list = document.createDocumentFragment();
        appendGroups(list, unsavedGroups, false, selected, reviewingSaved);
        appendGroups(list, savedGroups, true, selected, reviewingSaved);
        container.replaceChildren(list);
    }

    function resetSignature() {
        signature = null;
    }

    return {
        draw,
        resetSignature
    };
}
