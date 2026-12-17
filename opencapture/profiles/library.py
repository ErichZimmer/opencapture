import re

from ..adapters.registry import AdapterRegistry
from ..projects._records import decode_record
from ..projects.folders import app_data_root
from ..user_state import UserState
from ..validation import ProjectError, object_fields
from .definitions import (
    PROFILE_CATEGORIES,
    parse_profile,
    parse_profile_record,
)
from .records import CameraProfile, SynchronizerProfile


__all__ = [
    'ProfileLibrary',
]

_CATEGORY_KINDS = {
    category: kind for kind, category in PROFILE_CATEGORIES.items()
}
_PROFILE_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,119}')


def _library_record(library):
    result = {'revision': library['revision']}
    for category in PROFILE_CATEGORIES.values():
        result[category] = [item.as_record() for item in library[category]]

    return result


class ProfileLibrary:
    def __init__(self, folder=None, *, state=None, adapters=None):
        if state is None:
            state = UserState(folder, profiles_only=True)
        self.state = state
        self.lock = self.state.lock
        self.adapters = adapters

    def _records(self, manifest):
        library = {'revision': manifest['profileRevision']}

        for kind, category in PROFILE_CATEGORIES.items():
            records = []
            entries = manifest['profiles'][kind]

            for identifier, file in entries.items():
                path, contents = self.state.read(manifest, file)
                record = decode_record(contents, path.name)

                if (
                    not isinstance(record, dict)
                    or record.get('type') != kind
                    or record.get('id') != identifier
                ):
                    msg = (
                        f'Profile {path.name} does not match '
                        'its manifest entry.'
                    )
                    raise ProjectError(msg, 409)

                record.pop('type')
                records.append(parse_profile_record(category, record))

            library[category] = records

        return library

    def _adapter_ids(self, manifest):
        same_state = (
            self.adapters is None
            or self.adapters.state.root == self.state.root
        )
        if self.state.profile_prefix and same_state:
            return manifest['adapters']

        registry = self.adapters
        if registry is None:
            registry = AdapterRegistry(UserState(app_data_root()))
        return {row['id'] for row in registry.catalog()['adapters']}

    def read(self) -> dict:
        with self.lock:
            manifest = self.state.manifest()
            return _library_record(self._records(manifest))

    def change(
        self,
        category: str,
        identifier: str,
        body: dict,
        delete: bool = False,
    ) -> dict:
        kind = _CATEGORY_KINDS.get(category)
        if kind is None or not _PROFILE_ID.fullmatch(identifier):
            raise ProjectError('Unknown profile.', 404)

        keys = ('revision',) if delete else ('revision', 'profile')
        object_fields(body, keys, keys)

        revision = body['revision']
        if type(revision) is not int or revision < 1:
            msg = 'A valid profile library revision is required.'
            raise ProjectError(msg)

        with self.lock:
            manifest = self.state.manifest_for_update()
            library = self._records(manifest)
            records = library[category]

            previous = None
            previous_index = None
            for index, item in enumerate(records):
                if item.id == identifier:
                    previous = item
                    previous_index = index
                    break

            updated = None
            if not delete:
                payload = body['profile']
                if (
                    isinstance(previous, CameraProfile)
                    and isinstance(payload, dict)
                ):
                    # The depth editor has no controls for measured margins.
                    payload = {**previous.measured_margins(), **payload}

                updated = parse_profile(category, payload, identifier)

            if isinstance(updated, (CameraProfile, SynchronizerProfile)):
                if updated.adapter not in self._adapter_ids(manifest):
                    raise ProjectError('Choose an installed adapter.')

            if updated == previous:
                return _library_record(library)

            if revision != library['revision']:
                msg = (
                    'Another save changed the profile library. '
                    'Reopen Profiles to load the latest version.'
                )
                raise ProjectError(msg, 409)

            if updated is not None:
                target_name = updated.name.casefold()
                for item in records:
                    if (
                        item.id != identifier
                        and item.name.casefold() == target_name
                    ):
                        msg = 'A profile with this name already exists.'
                        raise ProjectError(msg)

            if previous is None:
                records.append(updated)
            elif delete:
                del records[previous_index]
            else:
                records[previous_index] = updated

            library['revision'] += 1
            manifest['profileRevision'] = library['revision']

            file = None
            contents = None
            if updated is not None:
                record = updated.as_record()
                file, contents = self.state.profile_file(kind, record)

            entries = manifest['profiles'][kind]
            self.state.replace(manifest, entries, identifier, file, contents)

            return _library_record(library)
