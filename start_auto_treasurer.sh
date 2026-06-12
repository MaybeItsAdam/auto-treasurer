#!/usr/bin/env bash
set -euo pipefail

cd ~/Documents/Automations/AutoTreasurer
PYTHON_SCRIPT="auto_treasurer.py"
REQUIREMENTS_FILE="requirements.txt"
PORT="${PORT:-1893}"
FLASK_PID=""
NGROK_PID=""
NGROK_LOG=""

cleanup() {
    echo -e "\nShutting down servers..."
    if [ -n "${FLASK_PID}" ] && kill -0 "${FLASK_PID}" 2>/dev/null; then
        kill "${FLASK_PID}"
    fi
    if [ -n "${NGROK_PID}" ] && kill -0 "${NGROK_PID}" 2>/dev/null; then
        kill "${NGROK_PID}"
    fi
    if [ -n "${NGROK_LOG}" ] && [ -f "${NGROK_LOG}" ]; then
        rm -f "${NGROK_LOG}"
    fi
    echo "Done."
}

trap cleanup EXIT

if ! command -v ngrok >/dev/null 2>&1; then
    echo "Error: ngrok is not installed or not in PATH."
    exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
    echo "Error: jq is required but not installed."
    exit 1
fi

if pgrep -x ngrok >/dev/null 2>&1; then
    echo "Error: An ngrok process is already running."
    echo "Please stop the existing ngrok agent first, then re-run this script."
    exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
    SYS_PYTHON="$(command -v python3 || command -v python || true)"
    if [ -z "${SYS_PYTHON}" ]; then
        echo "Error: Could not find python3 or python to create a virtual environment."
        exit 1
    fi
    echo "Creating virtual environment in .venv..."
    "${SYS_PYTHON}" -m venv .venv
fi

PYTHON_BIN=".venv/bin/python"
if [ ! -x "${PYTHON_BIN}" ]; then
    echo "Error: Expected virtual environment python at ${PYTHON_BIN}, but it was not found."
    exit 1
fi

echo "Using Python interpreter: ${PYTHON_BIN}"

if [ -f "${REQUIREMENTS_FILE}" ]; then
    DEPS_STAMP=".venv/.deps_installed"
    if [ ! -f "${DEPS_STAMP}" ] || [ "${REQUIREMENTS_FILE}" -nt "${DEPS_STAMP}" ]; then
        echo "Installing Python dependencies from ${REQUIREMENTS_FILE}..."
        "${PYTHON_BIN}" -m pip install --upgrade pip >/dev/null
        "${PYTHON_BIN}" -m pip install -r "${REQUIREMENTS_FILE}"
        touch "${DEPS_STAMP}"
    fi
else
    echo "Error: ${REQUIREMENTS_FILE} is missing."
    exit 1
fi

echo "Starting Python Flask server..."
"${PYTHON_BIN}" "${PYTHON_SCRIPT}" &
FLASK_PID=$!
sleep 2
if ! kill -0 "${FLASK_PID}" 2>/dev/null; then
    echo "Error: Flask server failed to start."
    exit 1
fi

echo "Starting ngrok for port ${PORT}..."
NGROK_LOG="$(mktemp -t autotreasurer-ngrok.XXXXXX.log)"
ngrok http "${PORT}" >"${NGROK_LOG}" 2>&1 &
NGROK_PID=$!
sleep 2
if ! kill -0 "${NGROK_PID}" 2>/dev/null; then
    echo "Error: ngrok failed to start."
    cat "${NGROK_LOG}"
    exit 1
fi

echo "Fetching ngrok public URL..."
NGROK_URL=""
NGROK_API_PORT=""
for _ in {1..15}; do
    for port in 4040 4041 4042 4043; do
        NGROK_URL="$(curl --silent --max-time 2 "http://127.0.0.1:${port}/api/tunnels" | jq -r '.tunnels[]? | select(.proto=="https") | .public_url' | head -n 1)"
        if [ -n "${NGROK_URL}" ] && [ "${NGROK_URL}" != "null" ]; then
            NGROK_API_PORT="${port}"
            break
        fi
    done
    if [ -n "${NGROK_URL}" ] && [ "${NGROK_URL}" != "null" ]; then
        break
    fi
    sleep 1
done

if [ -z "${NGROK_URL}" ] || [ "${NGROK_URL}" = "null" ]; then
    echo "Error: Could not retrieve ngrok URL."
    cat "${NGROK_LOG}"
    exit 1
fi

if command -v pbcopy >/dev/null 2>&1; then
    echo "${NGROK_URL}" | pbcopy
    CLIPBOARD_TOOL="pbcopy (macOS)"
elif command -v xclip >/dev/null 2>&1; then
    echo "${NGROK_URL}" | xclip -selection clipboard
    CLIPBOARD_TOOL="xclip (Linux)"
else
    CLIPBOARD_TOOL="a recognized tool. Please install pbcopy or xclip."
fi

echo -e "\n✅ Success! The ngrok URL has been copied to your clipboard via ${CLIPBOARD_TOOL}"
echo "   URL: ${NGROK_URL}"
echo "   Paste this into cell A1 of your Google Sheet."
echo -e "\nServer is running. Press Ctrl+C to shut down both processes."

wait "${FLASK_PID}"
wait "${NGROK_PID}"
