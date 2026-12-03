# divas-api
Python Flask web application for turning Digital Virginias metdata into OAI-PMH and/or other harvestable APIs

This API works by deploying the Digital Virginias Github repositories to a centralized folder on the filesystem, set by `data_dir` in config.yaml (default `../data`, relative to this repository). The web application reads OAI-PMH request parameters and outputs the required XML, reporting errors according to the 2.0 specification. The endpoint supports date granularity to the nearest second, according the the modification date of the file on the filesystem. `data_sync.py` pulls changes from the Github repositories so that the endpoint stays up to date with the latest changes by Digital Virginias partners (see Data below).

## File Description
**generate_oai_xml.py**: This script includes all of the functions necessary to process request parameters or command line arguments into OAI-PMH XML. The outputs of the API can be tested on the command line by passing arguments (see `python3 generate_oai_xml.py --help` for more information). 

**webapp.py**: This is a Flask webapp that maps the API to /oai. It includes the functions from generate_oai_xml.py for generating the output XML from the OAI-PMH endpoint.

## Metadata Formats
In the first phase, the OAI-PMH endpoint supports the `dplava` metadataPrefix, which will output the Digital Virginias Dublin Core metadata application profile verbatim from the XML file stored on the filesystem. Ultimately, more formats can be implemented that include minor normalization or transformation to improve quality and interoperability upon harvest into DPLA.

## Deployment
1. Create a folder in the filesystem and download all dplava Github repositories, except for the University of Virginia, which will have a different workflow (and also has an incompatible directory structure), for example, `/opt/dplava/data`
1. Download the divas-api Github repository elsewhere, for example, `/opt/dplava` 
1. Run in development/test mode on command line (which may require deploying a Python [virtual environment](https://python.land/virtual-environments/virtualenv)):
   1. Navigate to the divas-api folder and install required Python libraries: `pip install --no-cache-dir -r requirements.txt`
   1. Set `data_dir` in config.yaml if necessary, or fetch the data with `python data_sync.py`
   1. Start up the webapp: `flask --app webapp run`. Debug mode can be activated with `--debug` if actively testing code.
1. Production deployment: see Docker and AWS deployment below.

## Configuration
Settings live in `config.yaml`. Any of the keys listed in `settings.py` can be overridden with an environment variable named `DIVAS_<KEY>` (for example `DIVAS_BASE_ENDPOINT_URL` or `DIVAS_DATA_DIR`), and `DIVAS_CONFIG` can point at a different config file. `base_endpoint_url` must be the public URL of the `/oai` endpoint.

## Data
`data_sync.py` clones the partner repositories listed under `repositories` in `config.yaml` into `data_dir`, or updates them if already cloned. It then sets each XML file's modification time to the time of the last commit that changed it, following first-parent history so that a merged branch is dated by the merge. Record datestamps are therefore identical in every clone and survive container restarts. Each pass writes a summary to `data_dir/.last-sync.json`, which `/healthcheck` reports.

DPLA's harvester ([ingestion3](https://github.com/dpla/ingestion3)) always performs full `ListRecords` harvests and never sends `from`/`until`, so datestamps matter only to other, incremental harvesters.

## Testing
```
pip install -r requirements-dev.txt
pytest
```

## Docker
```
docker build -t divas-api .
docker run -p 8080:8080 -e DIVAS_BASE_ENDPOINT_URL=http://localhost:8080/oai divas-api
```
On startup the container syncs every repository (about 15 seconds), starts gunicorn on port 8080, and re-syncs in the background every `DIVAS_SYNC_INTERVAL_MINUTES` (default 240). To serve a directory you manage yourself, mount it at `/data` and set `DIVAS_SYNC_ENABLED=false`. Gunicorn is tuned with `GUNICORN_WORKERS`, `GUNICORN_THREADS` and `GUNICORN_TIMEOUT`.

`/healthcheck` always returns 200 while the app is serving, so a GitHub outage does not take the endpoint down; its body shows the last sync result.

## AWS deployment
A test instance runs on ECS Fargate behind UVA Library's public load balancer at `https://divas-api-dev.internal.lib.virginia.edu/oai`, so it can be checked with online OAI-PMH validators. It is defined in `divas-api.lib.virginia.edu/staging` in the uvalib terraform-infrastructure repository, with its settings in that directory's `environment.vars`. Production will be hosted by VCU.

Pushes to `main` run the AWS CodePipeline defined in `aws_cicd/pipelines/divas-api` of that repository: `pipeline/buildspec.yml` runs the tests (except the OAI-PMH protocol suite in `tests/test_oai.py`, so a failing checklist does not block deploying the test server), builds and pushes the image to ECR, and records its tag in the SSM parameter `/containers/uvalib/divas-api/latest`; `pipeline/deployspec.yml` applies the staging terraform and waits for `/version` to report the new tag.

Endpoints: `/oai` (OAI-PMH), `/healthcheck` (load balancer), `/version` (build tag).
