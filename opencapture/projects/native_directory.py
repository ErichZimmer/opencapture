import json
import sys
from pathlib import Path
from tkinter import Tk, filedialog


__all__ = [
    'tk_picker',
]


def tk_picker(initial: str, title: str, select_file: bool) -> str | None:
    owner = Tk()
    owner.withdraw()

    try:
        owner.attributes('-topmost', True)
        owner.update_idletasks()

        options = {'parent': owner, 'title': title, 'initialdir': initial}
        if select_file:
            path = filedialog.askopenfilename(
                **options,
                filetypes=[('Python adapters', '*.py')],
            )
        else:
            path = filedialog.askdirectory(**options, mustexist=True)

        return str(Path(path)) if path else None
    finally:
        owner.destroy()


if __name__ == '__main__':
    print(json.dumps(tk_picker(sys.argv[1], sys.argv[2], len(sys.argv) > 3)))
