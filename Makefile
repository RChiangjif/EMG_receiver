SHELL := /bin/bash

PROJECT_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PYTHON ?= $(PROJECT_ROOT)/.venv/bin/python
PIP ?= $(PROJECT_ROOT)/.venv/bin/pip
PORT ?= 8765
USBIPD ?= usbipd.exe
POWERSHELL ?= powershell.exe
BLUETOOTH_VIDPID ?= 8087:0026
CAMERA_VIDPID ?= 046d:082b

.PHONY: install dev run test attach-usb check-wsl-clock fix-wsl-clock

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

attach-usb: check-wsl-clock
	@grep -qi microsoft /proc/version || { echo "attach-usb is only needed in WSL2" >&2; exit 1; }
	@command -v "$(USBIPD)" >/dev/null || { echo "usbipd.exe not found" >&2; exit 1; }
	@cd "$(PROJECT_ROOT)" && PYTHONPATH="$(PROJECT_ROOT)/src" \
		$(PYTHON) -m emg_receiver.wsl_usb \
		--usbipd "$(USBIPD)" --powershell "$(POWERSHELL)" \
		--bluetooth-vidpid "$(BLUETOOTH_VIDPID)" \
		--camera-vidpid "$(CAMERA_VIDPID)"

# WSL's own agent keeps the clock on Windows time; a second NTP client fights
# it, so the clock runs 8% fast and jumps back every ~30 s.
check-wsl-clock:
	@if grep -qi microsoft /proc/version 2>/dev/null \
		&& grep -aq StartTimeSyncAgent /init 2>/dev/null \
		&& systemctl is-active --quiet systemd-timesyncd 2>/dev/null; then \
		echo "warning: systemd-timesyncd is fighting WSL's clock sync (clock runs 8% fast and jumps back every ~30 s); run 'make fix-wsl-clock' once" >&2; \
	fi

fix-wsl-clock:
	sudo sh "$(PROJECT_ROOT)/scripts/fix_wsl_clock.sh"
