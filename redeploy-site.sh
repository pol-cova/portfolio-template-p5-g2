#!/bin/bash

DIR_PROJECT="/root/portfolio-template-p5-g2"

cd "$DIR_PROJECT"

git fetch origin && git reset --hard origin/main

docker compose -f docker-compose.prod.yml down

docker compose -f docker-compose.prod.yml up -d --build