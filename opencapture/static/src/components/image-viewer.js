import {applyAutoscaleParam} from '../preferences.js';

export function createImageViewer(element, tree) {
    const image = element.querySelector('#project-image');
    const download = element.querySelector('#image-download');
    const empty = element.querySelector('#preview-empty');
    const imageStatus = empty.querySelector('strong');
    const createProject = empty.querySelector('button');
    const filename = element.querySelector('#frame-name');

    let imageRequest = 0;
    let showFilename = false;

    function reset(hasProject) {
        imageRequest++;
        delete tree.dataset.selectedImage;
        image.removeAttribute('src');
        image.hidden = true;
        image.alt = '';
        download.removeAttribute('href');
        download.hidden = true;
        filename.hidden = true;
        filename.textContent = '';

        empty.hidden = false;
        createProject.hidden = Boolean(hasProject);
        imageStatus.textContent = hasProject
            ? 'Select an image from images or calibration.'
            : 'No project open';
    }

    async function select(button) {
        const version = ++imageRequest;
        const original = button.dataset.image;
        const name = button.textContent;
        tree.querySelector('[data-image][aria-current]')?.removeAttribute('aria-current');
        tree.dataset.selectedImage = original;
        button.setAttribute('aria-current', 'true');

        download.href = original;
        download.hidden = false;
        filename.textContent = name;
        filename.hidden = true;
        image.hidden = true;
        empty.hidden = false;
        imageStatus.textContent = 'Loading ' + name + '…';

        const preview = new URL(original);
        preview.searchParams.set('preview', '1');
        applyAutoscaleParam(preview);
        image.alt = name;
        image.src = preview.href;

        try {
            await image.decode();
        } catch {
            if (version === imageRequest) {
                imageStatus.textContent = 'Could not open ' + name + '.';
            }
            return;
        }

        if (version === imageRequest) {
            image.hidden = false;
            empty.hidden = true;
            filename.hidden = !showFilename;
        }
    }

    function setShowFilename(visible) {
        showFilename = Boolean(visible);
        filename.hidden = image.hidden || !showFilename;
    }

    function getShowFilename() {
        return showFilename;
    }

    function reloadSelected() {
        const selected = tree.querySelector('[data-image][aria-current="true"]');
        if (selected) {
            void select(selected);
        }
    }

    return {
        reset,
        select,
        setShowFilename,
        getShowFilename,
        reloadSelected
    };
}
