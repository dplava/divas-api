"""
Author: Ethan Gruber
Date: November 2026
Function: Create an OAI-PMH wrapper on top of DPLAVA Github repositories of Dublin Core metadata.
Perform minor normalization of ETDF dates and make OAI-PMH more compatible with existing DPLA harvesting services
"""

import os, sys, datetime, time, yaml, base64
from dateutil.parser import isoparse
import xml.etree.ElementTree as ET
from typing import Union
from flask import Flask, request, redirect, Response
from markupsafe import escape
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

#include local OAI-PMH output processing functions
from generate_oai_xml import error, identify, list_sets, list_metadata_formats, list_identifiers_records, get_record, validate_token

with open("config.yaml", "r") as file:
    config = yaml.safe_load(file)

#acceptable metadataPrefixes
METADATA_PREFIXES = ["dplava", "dpla_map"]

#encryption/decryption of resumptionTokens    
kdf = Argon2id(
 salt=config["salt"].encode("utf-8"),
 length=32,
 iterations=1,
 lanes=4,
 memory_cost=2**21
)

key = base64.urlsafe_b64encode(kdf.derive(config["repository_domain"].encode("utf-8")))
fernet = Fernet(key)

app = Flask(__name__)

@app.route("/")
def main():
     return redirect("/oai", code=302)

#there is only a root in OAI PMH
@app.route("/oai")
def oai_pmh():
    
    verb = request.args.get('verb', '')
    metadataPrefix = request.args.get('metadataPrefix', '')
    setSpec = request.args.get('setSpec', '')
    resumptionToken = request.args.get('resumptionToken', '')
    identifier = request.args.get('identifier', '')
    
    #validate from and until parameters and convert to epoch time. If they are blank, then set from to 0 time from Epoch and until to current time. Otherwise use provided parameters
    if request.args.get('from') is not None:
        fromDate_valid = datetime_valid(request.args.get('from'), 'from')
        if fromDate_valid == True:
            fromDate = isoparse(request.args.get('from')).timestamp()
    else:
        fromDate_valid = True
        fromDate = 0
       
    if request.args.get('until') is not None:
        untilDate_valid = datetime_valid(request.args.get('until'), 'until')
        if untilDate_valid == True:
            untilDate = isoparse(request.args.get('until')).timestamp()
    else:
        untilDate_valid = True
        untilDate = time.time()        
    
    #validate resumptionToken components    
    resumptionToken_valid = validate_token(resumptionToken)
 
    #evaluate verb parameter to determine the particular OAI-PMH XML response
    if verb:
        if verb == "Identify":
            dom = identify(verb)
        elif verb == "ListMetadataFormats":
            dom = list_metadata_formats(verb)
        elif verb == "ListSets":
            dom = list_sets(verb)
        elif verb == "GetRecord":   
            if metadataPrefix not in METADATA_PREFIXES:
                dom = error(verb, code="cannotDisseminateFormat")
            elif len(identifier) == 0:    
                dom = error(verb, code="badArgument", message = "identifier is not set")   
            else:
                dom = get_record(verb, metadataPrefix, identifier)                
        elif verb == "ListIdentifiers" or verb == "ListRecords":
            #validate other responses
            if metadataPrefix not in METADATA_PREFIXES and len(resumptionToken) == 0:
                #metadataPrefix is not necessary for resumptionTokens
                dom = error(verb, code="cannotDisseminateFormat")
            elif fromDate_valid == False:
                dom = error(verb, code="badArgument", message = "from parameter is an invalid ISO dateTime")
            elif untilDate_valid == False:
                dom = error(verb, code="badArgument", message = "until parameter is an invalid ISO dateTime")
            elif len(resumptionToken) > 0 and resumptionToken_valid == False:
                dom = error(verb, code="badResumptionToken", message = "The value of the resumptionToken argument is invalid or expired.")
            elif len(resumptionToken) > 0 and resumptionToken_valid == True:
                #decode the resumptionToken into argument components
                decoded_token = fernet.decrypt(resumptionToken.encode('utf-8')).decode()
                
                #extract arguments from resumptionToken string
                pieces = decoded_token.split("/")                
                metadataPrefix = pieces[0]
                setSpec = pieces[1]
                fromDate = 0 if pieces[2] == "1970-01-01" else isoparse(pieces[2]).timestamp()
                untilDate = isoparse(pieces[3]).timestamp()
                
                dom = list_identifiers_records(verb, setSpec, metadataPrefix, fromDate, untilDate, resumptionToken)
            else:
                dom = list_identifiers_records(verb, setSpec, metadataPrefix, fromDate, untilDate, resumptionToken)
        else:
            dom = error(verb, code="badVerb")
    else:
        dom = error(verb, code="badVerb")
    
    ET.indent(dom, space="\t", level=0)    
    xml_str = ET.tostring(dom, encoding="utf-8", xml_declaration=True)        
    return Response(xml_str, mimetype="application/xml")
    
if __name__=="__main__":
    app.run(host="0.0.0.0", port=5000)