#!/bin/bash
cd "$(dirname "$0")" || exit 1
exec docker compose up --build app
