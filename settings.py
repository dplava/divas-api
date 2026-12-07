"""
Configuration shared by the web application and data_sync.py.

Settings come from config.yaml (or the file named by DIVAS_CONFIG). Any key listed in CONFIG_KEYS can be
overridden by an environment variable named DIVAS_<KEY>, e.g. DIVAS_BASE_ENDPOINT_URL, which is how the
container deployment sets per-environment values.
"""

import os
import yaml

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_KEYS = ("base_endpoint_url", "repository_name", "repository_domain", "admin_email", "data_dir",
               "github_org_url", "repositories")
LIST_KEYS = ("repositories",)  #comma-separated in the environment

def load_config():
    path = os.environ.get("DIVAS_CONFIG", os.path.join(BASE_DIR, "config.yaml"))
    with open(path, "r") as file:
        cfg = yaml.safe_load(file) or {}
    for key in CONFIG_KEYS:
        value = os.environ.get("DIVAS_" + key.upper())
        if value:
            cfg[key] = [v.strip() for v in value.split(",") if v.strip()] if key in LIST_KEYS else value
    return cfg

config = load_config()

#directory holding the partner repositories; a relative data_dir is resolved against this file's directory,
#not the current working directory
#DATA_DIR = os.path.abspath(os.path.join(BASE_DIR, config.get("data_dir", "../data")))

#the above creates an unwanted set/identifier structure
DATA_DIR = config.get("data_dir", "../data")

#name of the status file data_sync.py writes in DATA_DIR after each sync. It is hidden, so it is never served as a record.
SYNC_STATUS_NAME = ".last-sync.json"
