SHELL := /bin/bash

PROJECT_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PYTHON ?= $(PROJECT_ROOT)/.venv/bin/python
PIP ?= $(PROJECT_ROOT)/.venv/bin/pip
PORT ?= 8765
USBIPD ?= usbipd.exe
POWERSHELL ?= powershell.exe
BLUETOOTH_VIDPID ?= 8087:0026
CAMERA_VIDPID ?= 046d:082b

.PHONY: install dev run test attach-usb

install:
	$(PIP) install -e '.[camera,models,dev]'

run:
	cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src" \
		$(PYTHON) -m emg_receiver.cli serve --open --port "$(PORT)"

dev: attach-usb
	cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src" \
		$(PYTHON) -m emg_receiver.cli serve --reload --open --port "$(PORT)"

test:
	cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src:$(PROJECT_ROOT)" \
		MPLCONFIGDIR=/tmp/emg-receiver-matplotlib \
		$(PYTHON) -m unittest discover -s tests -t . -v

attach-usb:
	@grep -qi microsoft /proc/version || { echo "attach-usb is only needed in WSL2" >&2; exit 1; }
	@command -v "$(USBIPD)" >/dev/null || { echo "usbipd.exe not found" >&2; exit 1; }
	@cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src" \
		$(PYTHON) -m emg_receiver.wsl_usb \
		--usbipd "$(USBIPD)" --powershell "$(POWERSHELL)" \
		--bluetooth-vidpid "$(BLUETOOTH_VIDPID)" \
		--camera-vidpid "$(CAMERA_VIDPID)"
