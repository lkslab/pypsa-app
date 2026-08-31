-- First-boot bootstrap (docker-entrypoint-initdb.d): Prefect keeps its state in
-- its own database on the shared server. Runs as POSTGRES_USER, who owns it.
CREATE DATABASE prefect;
