"""Generate an offline demonstration through the same commands as the desktop UI."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from desktop.worker import Commands


def main():
    output = Path('outputs/demo').resolve()
    with TemporaryDirectory() as config:
        service = Commands(Path(config))
        kwargs = {'settings': {'output_dir': str(output)}}
        stop = Event()
        batch = service.execute('demo', kwargs, print, stop)
        reply = service.execute('generate', dict(**kwargs, batch_id=batch['batch_id'],
                                                  indices=[0, 6, 8]), print, stop)
        print(reply['report'])
        print(reply['path'])


if __name__ == '__main__':
    main()
