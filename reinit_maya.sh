#!/bin/bash

# reinit everything
cd /srv/maya-app/
docker compose down
rm recordings/* -f
docker rmi dorialab/mayaloop-app:latest
docker rmi mysql:8.0
# start and follow log
docker compose up -d
docker compose logs -f