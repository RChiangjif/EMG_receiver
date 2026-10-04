SHELL := /bin/bash

PROJECT_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PYTHON ?= $(PROJECT_ROOT)/.venv/bin/python
PIP ?= $(PROJECT_ROOT)/.venv/bin/pip
PORT ?= 8765
USBIPD ?= usbipd.exe
BLUETOOTH_VIDPID ?= 8087:0026
CAMERA_VIDPID ?= 046d:082b

.PHONY: install run run-wsl test list-usb attach-usb

install:
	$(PIP) install -e '.[camera,models,dev]'

run:
	cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src" \
		$(PYTHON) -m emg_receiver.cli serve --open --port "$(PORT)"

run-wsl: attach-usb run

test:
	cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src:$(PROJECT_ROOT)" \
		MPLCONFIGDIR=/tmp/emg-receiver-matplotlib \
		$(PYTHON) -m unittest discover -s tests -t . -v

list-usb:
	@command -v "$(USBIPD)" >/dev/null || { echo "usbipd.exe not found" >&2; exit 1; }
	@"$(USBIPD)" list

attach-usb:
	@grep -qi microsoft /proc/version || { echo "attach-usb is only needed in WSL2" >&2; exit 1; }
	@command -v "$(USBIPD)" >/dev/null || { echo "usbipd.exe not found" >&2; exit 1; }
	@set -euo pipefail; \
	devices="$$($(USBIPD) list | tr -d '\r')"; \
	for spec in "Bluetooth:$(BLUETOOTH_VIDPID)" "Camera:$(CAMERA_VIDPID)"; do \
		name="$${spec%%:*}"; vidpid="$${spec#*:}"; \
		busid="$$(awk -v wanted="$$vidpid" '$$1 ~ /^[0-9]+-[0-9]+$$/ && tolower($$2) == tolower(wanted) {print $$1; exit}' <<< "$$devices")"; \
		if [[ -z "$$busid" ]]; then echo "$$name $$vidpid not found" >&2; exit 1; fi; \
		echo "Attaching $$name at $$busid"; \
		"$(USBIPD)" attach --wsl --busid "$$busid" || { \
			echo "If the device is not shared, run as Administrator: usbipd bind --busid $$busid" >&2; \
			exit 1; \
		}; \
	done
