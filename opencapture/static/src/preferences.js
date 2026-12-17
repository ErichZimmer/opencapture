let autoscale = false;

export function autoscaleImages() {
    return autoscale;
}

export function setAutoscaleImages(enabled) {
    autoscale = Boolean(enabled);
    return autoscale;
}

export function applyAutoscaleParam(url) {
    if (autoscale) {
        url.searchParams.set('autoscale', '1');
    } else {
        url.searchParams.delete('autoscale');
    }

    return url;
}
