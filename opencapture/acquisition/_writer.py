import multiprocessing
import signal
from concurrent.futures import ThreadPoolExecutor

from ..dataset import RunDataset


__all__ = [
    '_DatasetWriter',
    '_WriterDisconnected',
    '_allocate_dataset',
    '_initialize_images',
    '_report_matches',
    '_serve_writer',
    '_write_metadata',
]

_writer_dataset: RunDataset


class _WriterDisconnected(ConnectionError):
    pass


def _allocate_dataset(plan, roots, image_layout, allocation_id):
    global _writer_dataset

    _writer_dataset = RunDataset(
        plan,
        roots,
        image_layout,
        initialize_images=False,
        allocation_id=allocation_id,
    )
    return _writer_dataset


def _initialize_images():
    _writer_dataset.initialize_images()


def _write_metadata(name, document):
    _writer_dataset.write_yaml(name, document)


def _report_matches(report):
    return _writer_dataset.report_matches(report)


def _serve_writer(connection, dataset):
    global _writer_dataset

    # The CLI translates console interrupts into a single stop intent.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _writer_dataset = dataset

    with connection:
        connection.send(None)
        while True:
            try:
                operation, args, kwargs = connection.recv()
            except EOFError:
                return

            try:
                value = operation(*args, **kwargs)
            except Exception as error:
                connection.send((False, str(error) or type(error).__name__))
            else:
                connection.send((True, value))


class _DatasetWriter:
    def __init__(self, dataset):
        context = multiprocessing.get_context('spawn')
        self.connection, child = context.Pipe()
        self.process = context.Process(
            target=_serve_writer,
            args=(child, dataset),
        )
        self.transport = ThreadPoolExecutor(max_workers=1)

        try:
            self.process.start()
        except BaseException:
            self.connection.close()
            self.transport.shutdown(wait=False)
            raise
        finally:
            child.close()

    def wait_ready(self):
        try:
            if not self.connection.poll(10):
                raise RuntimeError('Dataset writer did not become ready.')
            self.connection.recv()
        except (EOFError, OSError) as error:
            msg = 'Dataset writer disconnected before it was ready.'
            raise _WriterDisconnected(msg) from error

    def exchange(self, operation, args, kwargs):
        try:
            self.connection.send((operation, args, kwargs))
            ok, value = self.connection.recv()
        except (EOFError, OSError) as error:
            msg = 'Lost the dataset writer connection.'
            raise _WriterDisconnected(msg) from error

        if not ok:
            raise RuntimeError(value)

        return value

    def submit(self, operation, *args, **kwargs):
        return self.transport.submit(self.exchange, operation, args, kwargs)

    def close(self, terminate, timeout):
        if self.process is None:
            return

        if not terminate and self.process.is_alive():
            # With all exchanges acknowledged, EOF asks the child to exit.
            self.connection.close()
            self.process.join(timeout)

        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout)
        if self.process.is_alive():
            raise RuntimeError('Dataset writer exit could not be confirmed.')

        self.transport.shutdown(wait=False, cancel_futures=True)
        self.connection.close()
        self.process.close()
        self.process = None
