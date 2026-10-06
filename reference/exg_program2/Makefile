SHELL := /bin/bash

.DEFAULT_GOAL := run

MAKEFILE_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
PROJECT_ROOT := $(abspath $(MAKEFILE_DIR)/..)

USBIPD ?= usbipd.exe
POWERSHELL ?= powershell.exe
BLUETOOTH_BUSID ?=
CAMERA_BUSID ?=
BLUETOOTH_VIDPID ?= 8087:0026
CAMERA_VIDPID ?= 046d:082b
CAMERA_DEVICE ?= /dev/video0
PYTHON ?= $(PROJECT_ROOT)/.venv/bin/python

.PHONY: run run-exg run-camera attach-usb list-usb

run: attach-usb
	@set -u; \
	camera_pid=""; \
	exg_pid=""; \
	cleanup() { \
		for pid in "$$camera_pid" "$$exg_pid"; do \
			if [[ -n "$$pid" ]] && kill -0 "$$pid" 2>/dev/null; then \
				kill -TERM "$$pid" 2>/dev/null || true; \
			fi; \
		done; \
		for _ in {1..50}; do \
			alive=0; \
			for pid in "$$camera_pid" "$$exg_pid"; do \
				if [[ -n "$$pid" ]] && kill -0 "$$pid" 2>/dev/null; then alive=1; fi; \
			done; \
			if [[ "$$alive" -eq 0 ]]; then break; fi; \
			sleep 0.1; \
		done; \
		for pid in "$$camera_pid" "$$exg_pid"; do \
			if [[ -n "$$pid" ]] && kill -0 "$$pid" 2>/dev/null; then \
				kill -KILL "$$pid" 2>/dev/null || true; \
			fi; \
		done; \
		if [[ -n "$$camera_pid" ]]; then wait "$$camera_pid" 2>/dev/null || true; fi; \
		if [[ -n "$$exg_pid" ]]; then wait "$$exg_pid" 2>/dev/null || true; fi; \
	}; \
	on_signal() { \
		trap - EXIT INT TERM; \
		cleanup; \
		exit 130; \
	}; \
	trap on_signal INT TERM; \
	trap cleanup EXIT; \
	echo "Starting camera preview on $(CAMERA_DEVICE)..."; \
	( \
		cd "$(PROJECT_ROOT)"; \
		for _ in {1..30}; do \
			if [[ -e "$(CAMERA_DEVICE)" ]]; then break; fi; \
			sleep 0.1; \
		done; \
		if [[ ! -e "$(CAMERA_DEVICE)" ]]; then \
			echo "Error: $(CAMERA_DEVICE) did not appear after attaching the camera." >&2; \
			exit 1; \
		fi; \
		if [[ -r "$(CAMERA_DEVICE)" ]]; then \
			exec "$(PYTHON)" -u mediapipe/hand_tracking.py --camera "$(CAMERA_DEVICE)" --sessions-dir "$(PROJECT_ROOT)/sessions"; \
		fi; \
		if getent group video | tr ',' '\n' | grep -Fxq "$$(id -un)"; then \
			printf -v camera_command '%q ' "$(PYTHON)" -u mediapipe/hand_tracking.py --camera "$(CAMERA_DEVICE)" --sessions-dir "$(PROJECT_ROOT)/sessions"; \
			exec sg video -c "exec $$camera_command"; \
		fi; \
		echo "Error: current user cannot read $(CAMERA_DEVICE); add it to the video group." >&2; \
		exit 1; \
	) & \
	camera_pid=$$!; \
	echo "Starting EXG receiver..."; \
	( cd "$(MAKEFILE_DIR)" && exec "$(PYTHON)" -u realtime_exg_custom_sync.py ) & \
	exg_pid=$$!; \
	set +e; \
	wait -n "$$camera_pid" "$$exg_pid"; \
	status=$$?; \
	set -e; \
	trap - EXIT INT TERM; \
	cleanup; \
	exit "$$status"

run-exg:
	@cd "$(MAKEFILE_DIR)" && exec "$(PYTHON)" -u realtime_exg_custom_sync.py

run-camera:
	@cd "$(PROJECT_ROOT)" && exec "$(PYTHON)" -u mediapipe/hand_tracking.py --camera "$(CAMERA_DEVICE)" --sessions-dir "$(PROJECT_ROOT)/sessions"

attach-usb:
	@command -v "$(USBIPD)" >/dev/null 2>&1 || { \
		echo "Error: $(USBIPD) not found. Install usbipd-win or set USBIPD to its full path." >&2; \
		exit 1; \
	}
	@set -euo pipefail; \
	usb_list="$$("$(USBIPD)" list | tr -d '\r')"; \
	attach_device() { \
		name="$$1"; \
		busid="$$2"; \
		vidpid="$$3"; \
		if [[ -z "$$busid" ]]; then \
			busid="$$(printf '%s\n' "$$usb_list" | \
				awk -v wanted="$$vidpid" '$$1 ~ /^[0-9]+-[0-9]+$$/ && tolower($$2) == tolower(wanted) { print $$1; exit }')"; \
		fi; \
		if [[ -z "$$busid" ]]; then \
			echo "Error: $$name (VID:PID $$vidpid) was not found in usbipd.exe list." >&2; \
			exit 1; \
		fi; \
		device_line="$$(printf '%s\n' "$$usb_list" | \
			awk -v wanted="$$busid" '$$1 == wanted { print; found = 1; exit } END { exit !found }')" || { \
			echo "Error: $$name BUSID $$busid was not found in usbipd.exe list." >&2; \
			echo "Run 'make list-usb' and check the device connection." >&2; \
			exit 1; \
		}; \
		actual_vidpid="$$(awk '{ print $$2 }' <<< "$$device_line")"; \
		if [[ "$$actual_vidpid" != "$$vidpid" ]]; then \
			echo "Error: $$name BUSID $$busid is $$actual_vidpid, expected $$vidpid." >&2; \
			echo "Refusing to attach the wrong USB device: $$device_line" >&2; \
			exit 1; \
		fi; \
		echo "Detected $$name (VID:PID $$vidpid) at BUSID $$busid."; \
		case "$$device_line" in \
			*" Not shared") \
				echo "Binding/sharing $$name (BUSID $$busid) requires Windows Administrator privileges."; \
				echo "Approve the Windows UAC prompt to continue."; \
				if ! command -v "$(POWERSHELL)" >/dev/null 2>&1; then \
					echo "Error: $(POWERSHELL) not found; cannot request elevation." >&2; \
					echo "Run 'usbipd bind --busid $$busid' in an Administrator PowerShell, then retry." >&2; \
					exit 1; \
				fi; \
				usbipd_windows="$$(wslpath -w "$$(command -v "$(USBIPD)")")"; \
				powershell_command="\$$process = Start-Process -FilePath '$$usbipd_windows' -ArgumentList @('bind', '--busid', '$$busid') -Verb RunAs -Wait -PassThru; exit \$$process.ExitCode"; \
				if ! "$(POWERSHELL)" -NoProfile -Command "$$powershell_command"; then \
					echo "Error: could not bind/share $$name; UAC may have been cancelled." >&2; \
					echo "Run 'usbipd bind --busid $$busid' in an Administrator PowerShell, then retry." >&2; \
					exit 1; \
				fi; \
				echo "Attaching $$name (BUSID $$busid) to WSL..."; \
				"$(USBIPD)" attach --wsl --busid "$$busid"; \
				;; \
			*" Attached") \
				echo "$$name (BUSID $$busid) is already attached to WSL."; \
				;; \
			*" Shared") \
				echo "Attaching $$name (BUSID $$busid) to WSL..."; \
				"$(USBIPD)" attach --wsl --busid "$$busid"; \
				;; \
			*) \
				echo "Error: unrecognized usbipd state for $$name: $$device_line" >&2; \
				exit 1; \
				;; \
		esac; \
	}; \
	attach_device "Bluetooth" "$(BLUETOOTH_BUSID)" "$(BLUETOOTH_VIDPID)"; \
	attach_device "Camera" "$(CAMERA_BUSID)" "$(CAMERA_VIDPID)"

list-usb:
	@"$(USBIPD)" list
