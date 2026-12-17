PYTHON ?= python

.PHONY: all html latexpdf clean

all:
	$(PYTHON) build_docs.py

html:
	$(PYTHON) build_docs.py --html-only

latexpdf:
	$(PYTHON) build_docs.py --pdf-only

clean:
	rm -rf _build pdf/OpenCapture.pdf
