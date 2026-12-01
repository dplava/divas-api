"""
Author: Ethan Gruber
Date: November 2026
Function: Create an OAI-PMH wrapper on top of DPLAVA Github repositories of Dublin Core metadata.
Perform minor normalization of ETDF dates and make OAI-PMH more compatible with existing DPLA harvesting services
"""

import logging, os
from flask import Flask, request, redirect, Response, jsonify

#include local OAI-PMH output processing functions
from generate_oai_xml import handle_request, serialize
from data_sync import read_status

#"<date> <time> <LEVEL> ..." so CloudWatch error filters can match the third word; a no-op under gunicorn,
#whose logging is configured in gunicorn.conf.py
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = Flask(__name__)

@app.route("/")
def main():
    return redirect("/oai", code=302)

#there is only a root in OAI PMH. The spec allows both GET and form-encoded POST requests.
@app.route("/oai", methods=["GET", "POST"])
def oai_pmh():
    dom = handle_request(request.values.to_dict(flat=False))
    return Response(serialize(dom), mimetype="text/xml")

#load balancer health check. Always 200 while the app is serving, so a GitHub outage does not take the
#endpoint down; the body reports the last data sync for humans and monitoring.
@app.route("/healthcheck")
def healthcheck():
    return jsonify(status="ok", last_sync=read_status())

#the image's build tag; the deploy pipeline polls this until the new version is serving.
#pipeline/wait_for_version.sh reads the fourth '"'-separated field, so "build" must be the first key.
@app.route("/version")
def version():
    return Response('{"build":"%s"}\n' % os.environ.get("BUILD_TAG", "unknown"), mimetype="application/json")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
