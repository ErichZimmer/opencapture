from collections.abc import Callable

from flask import Blueprint, jsonify, request, send_file

from ..preview import autoscale_flag, encode_preview_png, resolve_preview_bits
from ..validation import ProjectError, object_fields
from .service import CalibrationService


__all__ = [
    'calibration_routes',
]


def _parse_group(raw):
    if raw is None:
        return None

    if not raw.isascii() or not raw.isdecimal() or len(raw) > 18:
        raise ProjectError('Invalid capture number.')

    return int(raw)


def _display_frame(projects, image, *, project, slot, autoscale=False):
    bits = resolve_preview_bits(image, projects, project, slot=slot)
    encoded = encode_preview_png(
        image,
        sensor_bits=bits,
        autoscale=autoscale,
    )

    return send_file(encoded, mimetype='image/png', max_age=0)


def _adapter_error(error):
    return jsonify(error=str(error)), 503


class _CalibrationAPI:
    def __init__(self, service, payload):
        self.service = service
        self.payload = payload

    def saved(self, project):
        with self.service.guard:
            groups = self.service.dataset_for(project).groups()

        return jsonify(groups=groups)

    def open_utility(self, project, token):
        data = self.payload()
        object_fields(data, ('retain',))
        retain = data.get('retain', True)

        return jsonify(self.service.open(project, token, retain=retain))

    def status(self, project, token):
        return jsonify(self.service.status(project, token))

    def apply(self, project, token, action):
        data = self.payload()
        return jsonify(self.service.action(project, token, action, data))

    def preview(self, project, token, slot):
        object_fields(self.payload(), ())
        image = self.service.preview(project, token, slot)
        response = _display_frame(
            self.service.projects,
            image,
            project=project,
            slot=slot,
            autoscale=autoscale_flag(request.args),
        )
        response.cache_control.no_store = True
        
        return response

    def frame(self, project, token, slot):
        group = _parse_group(request.args.get('group'))

        if token == 'saved':
            set_id = request.args.get('setId')
            path = request.args.get('path')
            if group is None or not set_id or not path:
                raise ProjectError('Select a frame from the saved set.')

            # Serialize the identity check and TIFF read with publication.
            with self.service.guard:
                dataset = self.service.dataset_for(project)
                image = dataset.frame(group, slot, set_id, path)
        else:
            image = self.service.image(project, token, slot, group)

        if image is None:
            return '', 204

        return _display_frame(
            self.service.projects,
            image,
            project=project,
            slot=slot,
            autoscale=autoscale_flag(request.args),
        )


def calibration_routes(
    service: CalibrationService,
    payload: Callable[[], dict],
) -> Blueprint:
    api = Blueprint(
        'calibration',
        __name__,
        url_prefix='/api/projects/<project>/calibration',
    )
    handlers = _CalibrationAPI(service, payload)

    api.add_url_rule('/saved', view_func=handlers.saved, methods=['GET'])
    api.add_url_rule(
        '/<token>',
        view_func=handlers.open_utility,
        methods=['POST'],
    )
    api.add_url_rule('/<token>', view_func=handlers.status, methods=['GET'])
    api.add_url_rule(
        '/<token>/<action>',
        view_func=handlers.apply,
        methods=['POST'],
    )
    api.add_url_rule(
        '/<token>/preview/<slot>',
        view_func=handlers.preview,
        methods=['POST'],
    )
    api.add_url_rule(
        '/<token>/frame/<slot>',
        view_func=handlers.frame,
        methods=['GET'],
    )
    api.register_error_handler(RuntimeError, _adapter_error)

    return api
