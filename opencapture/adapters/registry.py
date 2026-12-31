import hashlib
import inspect
import os
import re
import sys
from functools import partial
from pathlib import Path
from threading import RLock
from types import ModuleType

from ..projects.folders import app_data_root
from ..user_state import (
    MANIFEST,
    STARTER,
    UserState,
    read_regular_file,
    state_path,
)
from ..validation import ADAPTER_ID, ProjectError
from .camera import CameraAdapter
from .synchronizer import SynchronizerAdapter


__all__ = [
    'ADAPTER_EXPORTS',
    'AdapterRegistry',
    'MODULE_LOCK',
    'SHIPPED_NAMES',
    'adapter_code',
    'adapter_module',
    'camera_class',
    'selected_camera',
    'selected_synchronizer',
    'synchronizer_class',
]

ADAPTER_EXPORTS = {
    'basler': ('camera_adapter',),
    'generic_genicam': ('camera_adapter',),
    'opensync': ('synchronizer_adapter',),
}
SHIPPED_NAMES = {
    'basler': 'Basler',
    'generic_genicam': 'Generic GenICam',
    'opensync': 'OpenSync',
}
MODULE_LOCK = RLock()


def adapter_code(path: Path, source: bytes):
    try:
        return compile(source, str(path), 'exec', dont_inherit=True)
    except (SyntaxError, ValueError) as error:
        msg = f'Cannot compile adapter {path.name}: {error}'
        raise ProjectError(msg, 409) from error


def adapter_module(identifier: str, path: Path, source: bytes) -> ModuleType:
    versioned_source = os.fsencode(path) + b'\0' + source
    version = hashlib.sha256(versioned_source).hexdigest()
    name = f'_opencapture_{identifier}_{version}'

    with MODULE_LOCK:
        if name in sys.modules:
            return sys.modules[name]

        code = adapter_code(path, source)
        # Execute the supplied bytes without a second read or bytecode cache.
        module = ModuleType(name)
        module.__file__ = str(path)
        sys.modules[name] = module

        try:
            exec(code, vars(module))

            for export in ADAPTER_EXPORTS.get(identifier, ()):
                if not callable(getattr(module, export, None)):
                    raise ValueError(f'missing callable {export}')

            camera_class(module)
            synchronizer_class(module)
        except Exception as error:
            sys.modules.pop(name, None)
            msg = f'Cannot load adapter {path.name}: {error}'
            raise ProjectError(msg, 409) from error
        except BaseException:
            sys.modules.pop(name, None)
            raise

        return module


def _adapter_class(module, export, interface):
    adapter = getattr(module, export, None)
    if adapter is None:
        return None

    if not isinstance(adapter, type) or not issubclass(adapter, interface):
        msg = f'Export a {interface.__name__} subclass as {export}.'
        raise ProjectError(msg)

    if inspect.isabstract(adapter):
        missing = ', '.join(sorted(adapter.__abstractmethods__))
        kind = export.removesuffix('_adapter')
        msg = f'The {kind} adapter must implement {missing}.'
        raise ProjectError(msg)

    return adapter


def camera_class(module: ModuleType) -> type[CameraAdapter] | None:
    return _adapter_class(module, 'camera_adapter', CameraAdapter)


def synchronizer_class(
    module: ModuleType,
) -> type[SynchronizerAdapter] | None:
    return _adapter_class(
        module,
        'synchronizer_adapter',
        SynchronizerAdapter,
    )


def selected_camera(identifier: str, registry=None):
    """
    Return a zero-argument factory for the registered camera adapter.

    Parameters
    ----------
    identifier : str
        Adapter identifier from a camera profile (for example ``'basler'``
        or ``'generic_genicam'``).
    registry : AdapterRegistry or None, optional
        Registry to query. Defaults to ``AdapterRegistry.available`` for
        the default ``~/.opencapture`` state directory.

    Returns
    -------
    callable
        Zero-argument factory instantiating the camera adapter (binding
        ``registry.state`` via ``from_state`` when defined).

    Raises
    ------
    ProjectError
        If ``identifier`` is not registered or does not implement
        ``CameraAdapter``.
    """
    if registry is None:
        registry = AdapterRegistry.available(app_data_root())

    driver = registry.camera(identifier)
    factory = getattr(driver, 'from_state', None)
    
    return partial(factory, registry.state) if factory else driver


def selected_synchronizer(
    identifier: str,
    registry=None,
) -> type[SynchronizerAdapter]:
    """
    Return the concrete ``SynchronizerAdapter`` subclass for ``identifier``.

    Parameters
    ----------
    identifier : str
        Adapter identifier from a synchronizer profile.
    registry : AdapterRegistry or None, optional
        Registry to query. Defaults to ``AdapterRegistry.available`` for
        the default ``~/.opencapture`` state directory.

    Returns
    -------
    type of SynchronizerAdapter
        Concrete ``SynchronizerAdapter`` subclass.

    Raises
    ------
    ProjectError
        If ``identifier`` is not registered or does not implement
        ``SynchronizerAdapter``.
    """
    if registry is None:
        registry = AdapterRegistry.available(app_data_root())

    return registry.synchronizer(identifier)


class AdapterRegistry:
    """
    Manage hash-verified camera and synchronizer adapter modules.

    Parameters
    ----------
    state : UserState
        Managed application state storing the adapter manifest and files.

    Attributes
    ----------
    state : UserState
        Backing managed state store.
    """

    def __init__(self, state: UserState) -> None:
        self.state = state

    @classmethod
    def installed(cls, state_root: Path) -> 'AdapterRegistry | None':
        """
        Open an existing registry at ``state_root`` without initializing it.

        Parameters
        ----------
        state_root : Path
            Path to the user app-data directory.

        Returns
        -------
        AdapterRegistry or None
            Registry backed by ``state_root`` if its manifest exists, else
            ``None``.
        """
        if (state_root / MANIFEST).exists():
            return cls(UserState(state_root, initialize=False))
        
        return None

    @classmethod
    def available(cls, state_root: Path) -> 'AdapterRegistry':
        """
        Return the installed registry or fall back to the starter defaults.

        Parameters
        ----------
        state_root : Path
            Path to the user app-data directory.

        Returns
        -------
        AdapterRegistry
            Installed user registry if present, otherwise a read-only
            registry backed by the shipped starter defaults.
        """
        installed = cls.installed(state_root)
        if installed is not None:
            return installed
        
        return cls(UserState(STARTER, initialize=False))

    def catalog(self) -> dict:
        """
        Return the current adapter revision and sorted adapter metadata list.

        Returns
        -------
        dict
            Mapping with keys ``'revision'`` and ``'adapters'``.
        """
        with self.state.lock:
            return self._catalog(self.state.manifest())

    def _catalog(self, manifest):
        details = manifest.get('adapterDetails', {})
        records = []

        for identifier, file in manifest['adapters'].items():
            name = details.get(identifier, {}).get('name')
            if name is None:
                name = SHIPPED_NAMES.get(identifier, identifier)

            records.append(
                {
                    'id': identifier,
                    'name': name,
                    'path': str(state_path(self.state.root, file)),
                }
            )

        records.sort(key=lambda record: record['name'].casefold())

        return {
            'revision': manifest.get('adapterRevision', 1),
            'adapters': records,
        }

    def load(self, identifier: str) -> ModuleType:
        """
        Verify integrity and execute the registered adapter ``identifier``.

        Parameters
        ----------
        identifier : str
            Adapter identifier indexed in the state manifest.

        Returns
        -------
        types.ModuleType
            Loaded adapter module.

        Raises
        ------
        ProjectError
            If ``identifier`` is missing, tampered, or fails to load.
        """
        with self.state.lock:
            manifest = self.state.manifest()
            adapter_path = manifest['adapters'].get(identifier)
            if adapter_path is None:
                msg = (
                    f'No OpenCapture adapter is indexed for {identifier}.'
                )
                raise ProjectError(msg, 409)

            path, source = self.state.read(manifest, adapter_path)

        return adapter_module(identifier, path, source)

    def camera(self, identifier: str) -> type[CameraAdapter]:
        """
        Load and return the ``CameraAdapter`` class for ``identifier``.

        Parameters
        ----------
        identifier : str
            Registered adapter identifier.

        Returns
        -------
        type of CameraAdapter
            Concrete ``CameraAdapter`` subclass.

        Raises
        ------
        ProjectError
            If the adapter does not export a concrete ``CameraAdapter``.
        """
        adapter = camera_class(self.load(identifier))
        if adapter is None:
            msg = (
                f'Adapter {identifier!r} does not implement CameraAdapter.'
            )
            raise ProjectError(msg)

        return adapter

    def synchronizer(self, identifier: str) -> type[SynchronizerAdapter]:
        """
        Load and return the ``SynchronizerAdapter`` class for ``identifier``.

        Parameters
        ----------
        identifier : str
            Registered adapter identifier.

        Returns
        -------
        type of SynchronizerAdapter
            Concrete ``SynchronizerAdapter`` subclass.

        Raises
        ------
        ProjectError
            If the adapter does not export a concrete
            ``SynchronizerAdapter``.
        """
        adapter = synchronizer_class(self.load(identifier))
        if adapter is None:
            msg = (
                f'Adapter {identifier!r} does not implement '
                'SynchronizerAdapter.'
            )
            raise ProjectError(msg)

        return adapter

    def save(
        self,
        identifier: str,
        name: str,
        revision: int,
        source_path: str | Path | None = None,
    ) -> dict:
        if not ADAPTER_ID.fullmatch(identifier):
            raise ProjectError('Unknown adapter.', 404)
        if type(revision) is not int or revision < 1:
            msg = 'A valid adapter library revision is required.'
            raise ProjectError(msg)
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            msg = 'Enter an adapter name of up to 120 characters.'
            raise ProjectError(msg)

        name = name.strip()
        contents = None
        if source_path is not None:
            path = Path(source_path)
            if not path.is_absolute() or path.suffix.lower() != '.py':
                raise ProjectError('Choose a Python adapter file (.py).')

            contents = read_regular_file(path)
            adapter_code(path, contents)

        with self.state.lock:
            manifest = self.state.manifest_for_update()
            catalog = self._catalog(manifest)
            if revision != catalog['revision']:
                msg = (
                    'Another save changed the adapter library. '
                    'Reopen Manage Adapters.'
                )
                raise ProjectError(msg, 409)

            records = catalog['adapters']
            previous = None
            for item in records:
                if item['id'] == identifier:
                    previous = item
                    break

            duplicate = any(
                item['id'] != identifier
                and item['name'].casefold() == name.casefold()
                for item in records
            )
            if duplicate:
                msg = 'An adapter with this name already exists.'
                raise ProjectError(msg, 409)

            adapters = manifest['adapters']
            if contents is None:
                if previous is None:
                    raise ProjectError('Choose an adapter file with Browse.')
                if previous['name'] == name:
                    return catalog

                _, contents = self.state.read(manifest, adapters[identifier])

            stem = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
            stem = stem[:45].rstrip('-') or identifier
            destination = f'adapters/{stem}.py'

            details = {item['id']: {'name': item['name']} for item in records}
            details[identifier] = {'name': name}
            manifest['adapterDetails'] = details
            manifest['adapterRevision'] = revision + 1

            self.state.replace(
                manifest,
                adapters,
                identifier,
                destination,
                contents,
            )

            return self._catalog(manifest)

    def install(self, identifier: str, source_path: str | Path) -> str:
        """
        Validate, execute, and install a Python adapter file under an ID.

        Parameters
        ----------
        identifier : str
            Lowercase ASCII identifier of 1 to 45 characters matching
            ``[a-z0-9][a-z0-9_-]*``.
        source_path : str or Path
            Filesystem path to the Python adapter module to install.

        Returns
        -------
        str
            State-relative file path assigned to ``identifier``.

        Raises
        ------
        ProjectError
            If ``identifier`` is invalid or the adapter fails to compile or
            load.
        """
        if not ADAPTER_ID.fullmatch(identifier):
            raise ProjectError('Choose a valid adapter ID.')

        path = Path(source_path).expanduser().resolve()
        source = read_regular_file(path)
        adapter_module(identifier, path, source)

        with self.state.lock:
            manifest = self.state.manifest_for_update()
            adapters = manifest['adapters']
            destination = f'adapters/{identifier}.py'
            manifest['adapterRevision'] = (
                manifest.get('adapterRevision', 1) + 1
            )
            self.state.replace(
                manifest,
                adapters,
                identifier,
                destination,
                source,
            )
            return adapters[identifier]
