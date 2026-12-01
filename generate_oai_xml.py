"""
Author: Ethan Gruber
Date: November 2026
Function: Generate OAI-PMH XML from the directory structure of Github repositories of Dublic Core metadata.
This script operates on the command line for test purposes by providing OAI verbs to generate XML responses. It can be included to run as a Flask webapp.
Perform minor normalization of ETDF dates and make OAI-PMH more compatible with existing DPLA harvesting services

Directory layout under DATA_DIR maps onto OAI-PMH as follows:
    DATA_DIR/org/collection/item.xml  ->  setSpec "org:collection", identifier "oai:<domain>:org:collection:item"
    DATA_DIR/org/item.xml             ->  setSpec "org",            identifier "oai:<domain>:org:item"
Identifiers must be URIs, so each path component is percent-encoded (a space becomes %20). setSpecs may only
contain URI unreserved characters, and not "%", so any other character in a directory name becomes "_".
The modification time of each file is its datestamp (UTC, second granularity).
"""

import argparse, base64, datetime, glob, json, logging, os, re, time
import functools, urllib.parse
import xml.etree.ElementTree as ET
from edtf import parse_edtf, struct_time_to_date

log = logging.getLogger(__name__)

#config.yaml with DIVAS_<KEY> environment overrides, and the directory holding the partner repositories
from settings import config, DATA_DIR, SYNC_STATUS_NAME

PREFIX = "oai:" + config["repository_domain"]
ROWS = 100

#------------------------
#XML NAMESPACES
#------------------------

OAI_NS = "http://www.openarchives.org/OAI/2.0/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
OAI_SCHEMA_LOCATION = OAI_NS + " http://www.openarchives.org/OAI/2.0/OAI-PMH.xsd"
DC_NS = "http://purl.org/dc/elements/1.1/"
DCTERMS_NS = "http://purl.org/dc/terms/"
EDM_NS = "http://www.europeana.eu/schemas/edm/"
DPLAVA_NS = "http://dplava.lib.virginia.edu"
DPLA_NS = "http://dp.la/about/map/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
ORE_NS = "http://www.openarchives.org/ore/terms/"
SVCS_NS = "http://rdfs.org/sioc/services#"

#prefixes used when serializing embedded metadata records
for _prefix, _uri in {
    "dc": DC_NS,
    "dcterms": DCTERMS_NS,
    "edm": EDM_NS,
    "dplava": DPLAVA_NS,
    "dpla": DPLA_NS,
    "rdf": RDF_NS,
    "ore": ORE_NS,
    "svcs": SVCS_NS,
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
    "xsi": XSI_NS,
    "": OAI_NS,  #OAI-PMH elements are written in the default namespace
}.items():
    ET.register_namespace(_prefix, _uri)

def q(ns, tag):
    """Qualify a tag or attribute name with a namespace."""
    return f"{{{ns}}}{tag}"

def oai(tag):
    """Qualify a tag name with the OAI-PMH namespace."""
    return f"{{{OAI_NS}}}{tag}"

def sub(parent, tag, text=None, **attrib):
    """Append an OAI-PMH namespaced child element."""
    el = ET.SubElement(parent, oai(tag), attrib)
    if text is not None:
        el.text = text
    return el

def serialize(root):
    """Indent and serialize an OAI-PMH response. All elements are namespace-qualified, so ElementTree
    declares exactly the namespaces in use and never emits duplicate xmlns attributes."""
    ET.indent(root, space="\t", level=0)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)

#----------------------
#REQUEST HANDLING
#----------------------

#arguments permitted for each verb. An exclusive argument must be the only argument besides verb.
VERBS = {
    "Identify":            {"required": (), "optional": ()},
    "ListMetadataFormats": {"required": (), "optional": ("identifier",)},
    "ListSets":            {"required": (), "optional": (), "exclusive": "resumptionToken"},
    "GetRecord":           {"required": ("identifier", "metadataPrefix"), "optional": ()},
    "ListIdentifiers":     {"required": ("metadataPrefix",), "optional": ("from", "until", "set"), "exclusive": "resumptionToken"},
    "ListRecords":         {"required": ("metadataPrefix",), "optional": ("from", "until", "set"), "exclusive": "resumptionToken"},
}

def handle_request(args):
    """Turn request arguments into an OAI-PMH response element.

    args maps each argument name to a list of values, e.g. Flask's request.values.to_dict(flat=False).
    """
    verbs = args.get("verb", [])
    if len(verbs) != 1 or verbs[0] not in VERBS:
        return error("badVerb")
    verb = verbs[0]

    repeated = sorted(k for k, v in args.items() if len(v) > 1)
    if repeated:
        return error("badArgument", "Repeated argument(s): " + ", ".join(repeated))

    params = {k: v[0] for k, v in args.items() if k != "verb"}
    rules = VERBS[verb]
    exclusive = rules.get("exclusive")

    if exclusive and exclusive in params:
        if len(params) > 1:
            return error("badArgument", f"{exclusive} is an exclusive argument and may only be combined with verb")
    else:
        allowed = rules["required"] + rules["optional"]
        illegal = sorted(k for k in params if k not in allowed)
        if illegal:
            return error("badArgument", "Illegal argument(s) for " + verb + ": " + ", ".join(illegal))
        missing = [k for k in rules["required"] if not params.get(k)]
        if missing:
            return error("badArgument", "Missing required argument(s): " + ", ".join(missing))

    request_attrs = {"verb": verb, **params}

    if verb == "Identify":
        return identify(request_attrs)

    if verb == "ListMetadataFormats":
        identifier = params.get("identifier")
        if identifier and identifier_to_path(identifier) is None:
            return error("idDoesNotExist", request_attrs=request_attrs)
        return list_metadata_formats(request_attrs)

    if verb == "ListSets":
        #sets are not paged, so any resumptionToken is invalid
        if "resumptionToken" in params:
            return error("badResumptionToken", request_attrs=request_attrs)
        return list_sets(request_attrs)

    if verb == "GetRecord":
        if params["metadataPrefix"] not in METADATA_FORMATS:
            return error("cannotDisseminateFormat", request_attrs=request_attrs)
        return get_record(request_attrs, params["identifier"], params["metadataPrefix"])

    #ListIdentifiers / ListRecords
    if "resumptionToken" in params:
        token = decode_token(params["resumptionToken"])
        if token is None:
            return error("badResumptionToken", request_attrs=request_attrs)
        return list_identifiers_records(request_attrs, token)

    if params["metadataPrefix"] not in METADATA_FORMATS:
        return error("cannotDisseminateFormat", request_attrs=request_attrs)

    fromDate, untilDate = 0, int(time.time())
    granularities = set()
    for name in ("from", "until"):
        if name in params:
            parsed = parse_oai_date(params[name], name)
            if parsed is None:
                return error("badArgument", f"{name} argument is not a valid date (YYYY-MM-DD or YYYY-MM-DDThh:mm:ssZ)")
            if name == "from":
                fromDate = parsed[0]
            else:
                untilDate = parsed[0]
            granularities.add(parsed[1])
    if len(granularities) > 1:
        return error("badArgument", "from and until arguments must have the same granularity")

    token = {"prefix": params["metadataPrefix"], "set": params.get("set", ""), "from": fromDate, "until": untilDate,
             "after": None, "cursor": 0}
    return list_identifiers_records(request_attrs, token)

#----------------------
#OAI-PMH VERB RESPONSES
#----------------------

# --- IDENTIFY --- #
#provide content hub metadata
def identify(request_attrs):
    root = construct_dom(request_attrs)

    files = list_files("", 0, float("inf"))
    earliest = min((mtime for _, mtime in files), default=int(time.time()))

    node = sub(root, "Identify")
    sub(node, "repositoryName", config["repository_name"])
    sub(node, "baseURL", config["base_endpoint_url"])
    sub(node, "protocolVersion", "2.0")
    sub(node, "adminEmail", config["admin_email"])
    sub(node, "earliestDatestamp", format_datestamp(earliest))
    sub(node, "deletedRecord", "no")
    sub(node, "granularity", "YYYY-MM-DDThh:mm:ssZ")

    return root

# --- LIST IDENTIFIERS AND LIST RECORDS --- #
def list_identifiers_records(request_attrs, token):
    """token holds the harvest state: metadata prefix, set, from, until, cursor, and 'after', the relative path of the last
    item already delivered (None on the first page). Paging by 'after' rather than by numeric offset means
    files that change mid-harvest do not shift later items into pages already delivered."""
    verb = request_attrs["verb"]
    files = list_files(token["set"], token["from"], token["until"])
    total = len(files)

    if total == 0:
        return error("noRecordsMatch", request_attrs=request_attrs)

    remaining = files if token["after"] is None else [f for f in files if f[0] > token["after"]]
    if not remaining:
        return error("badResumptionToken", request_attrs=request_attrs)

    page = remaining[:ROWS]
    root = construct_dom(request_attrs)
    node = sub(root, verb)
    generate_items(verb, node, page, token["prefix"])

    #a resumptionToken element is required on every page of a multi-page list; it is empty on the last page
    if total > ROWS:
        if len(remaining) > ROWS:
            next_token = dict(token, after=page[-1][0], cursor=token["cursor"] + len(page))
            text = encode_token(next_token)
        else:
            text = ""
        sub(node, "resumptionToken", text, completeListSize=str(total), cursor=str(token["cursor"]))

    return root

#return a sorted list of (path relative to DATA_DIR, modification epoch seconds) for XML files within a set
#and a datestamp range. Records in "org:collection" also belong to the parent set "org".
def list_files(setSpec, fromDate, untilDate):
    return [(relpath, modified) for relpath, modified in all_files()
            if fromDate <= modified <= untilDate and in_set(relpath, setSpec)]

def in_set(relpath, setSpec):
    if not setSpec:
        return True
    record_set = directory_set(os.path.dirname(relpath))
    return record_set == setSpec or record_set.startswith(setSpec + ":")

#(DATA_DIR, status file mtime, files) from the last scan
_file_cache = (None, None, None)

def all_files():
    """Sorted (relpath, mtime) for every XML file under DATA_DIR.

    Scanning ~40,000 files takes about half a second, so when data_sync.py manages DATA_DIR the scan is
    cached until the next sync finishes (signalled by its status file changing). Without a status file,
    e.g. a mounted or hand-managed directory, every call rescans so changes are always seen."""
    global _file_cache
    try:
        marker = os.stat(os.path.join(DATA_DIR, SYNC_STATUS_NAME)).st_mtime_ns
    except OSError:
        marker = None

    cached_dir, cached_marker, cached_files = _file_cache
    if marker is not None and cached_dir == DATA_DIR and cached_marker == marker:
        return cached_files

    files = []
    for path in glob.glob(os.path.join(glob.escape(DATA_DIR), "**", "*.xml"), recursive=True):
        try:
            files.append((os.path.relpath(path, DATA_DIR), int(os.path.getmtime(path))))
        except OSError:
            continue
    files.sort()

    if marker is not None:
        _file_cache = (DATA_DIR, marker, files)
    return files

#generate each header with included metadata, extracted directly from XML file on filesystem
def generate_items(verb, node, file_list, metadataPrefix):
    for relpath, modified in file_list:
        identifier, setSpec = describe(relpath)
        header = generate_header(identifier, modified, setSpec)

        if verb == "ListIdentifiers":
            node.append(header)
        else:
            metadata = load_metadata(relpath)
            if metadata is not None:
                metadata = disseminate(metadata, metadataPrefix, relpath)
            if metadata is None:
                continue
            record = sub(node, "record")
            record.append(header)
            sub(record, "metadata").append(metadata)

    return node

#generate header element for ListIdentifiers, ListRecords, or GetRecord
def generate_header(identifier, modified, setSpec):
    header = ET.Element(oai("header"))
    sub(header, "identifier", identifier)
    sub(header, "datestamp", format_datestamp(modified))
    if setSpec:
        sub(header, "setSpec", setSpec)
    return header

# --- LIST METADATA FORMATS --- #
def list_metadata_formats(request_attrs):
    root = construct_dom(request_attrs)

    node = sub(root, "ListMetadataFormats")
    for metadataPrefix, (schema, namespace, _) in METADATA_FORMATS.items():
        metadataFormat = sub(node, "metadataFormat")
        sub(metadataFormat, "metadataPrefix", metadataPrefix)
        if schema:
            sub(metadataFormat, "schema", schema)
        sub(metadataFormat, "metadataNamespace", namespace)

    return root

# --- LIST SETS --- #
#every directory that directly contains XML files is a set, so each record's setSpec appears in ListSets
def list_sets(request_attrs):
    root = construct_dom(request_attrs)

    #setSpec -> setName; the name keeps the directory's own spelling, e.g. "hsc:Log Cabin" for "hsc:Log_Cabin"
    sets = {}
    for relpath, _ in all_files():
        setSpec = describe(relpath)[1]
        if setSpec:
            sets.setdefault(setSpec, ":".join(relpath.split(os.sep)[:-1]))

    node = sub(root, "ListSets")
    for setSpec in sorted(sets):
        set_node = sub(node, "set")
        sub(set_node, "setSpec", setSpec)
        sub(set_node, "setName", sets[setSpec])

    return root

# --- GET RECORD --- #
def get_record(request_attrs, identifier, metadataPrefix):
    path = identifier_to_path(identifier)
    relpath = os.path.relpath(path, DATA_DIR) if path else None
    metadata = load_metadata(relpath) if path else None
    if metadata is None:
        return error("idDoesNotExist", request_attrs=request_attrs)
    metadata = disseminate(metadata, metadataPrefix, relpath)
    if metadata is None:
        return error("cannotDisseminateFormat", request_attrs=request_attrs)

    root = construct_dom(request_attrs)
    node = sub(root, "GetRecord")
    record = sub(node, "record")
    record.append(generate_header(identifier, int(os.path.getmtime(path)), describe(relpath)[1]))
    sub(record, "metadata").append(metadata)

    return root

# --- ERRORS --- #
ERROR_MESSAGES = {
    "badVerb": "Value of the verb argument is not a legal OAI-PMH verb, the verb argument is missing, or the verb argument is repeated.",
    "badArgument": "The request includes illegal arguments, is missing required arguments, includes a repeated argument, or values for arguments have an illegal syntax.",
    "badResumptionToken": "The value of the resumptionToken argument is invalid or expired.",
    "cannotDisseminateFormat": "The metadata format identified by the value given for the metadataPrefix argument is not supported by the item or by the repository.",
    "idDoesNotExist": "The value of the identifier argument is unknown or illegal in this repository.",
    "noRecordsMatch": "The combination of the values of the from, until, and set arguments results in an empty list.",
}

def error(code, message=None, request_attrs=None):
    #the spec requires that the request element carry no attributes for badVerb and badArgument errors
    if code in ("badVerb", "badArgument"):
        request_attrs = None
    root = construct_dom(request_attrs)
    sub(root, "error", message or ERROR_MESSAGES[code], code=code)
    return root

# CONSTRUCT DOM for OAI-PMH ROOT ELEMENT
def construct_dom(request_attrs=None):
    root = ET.Element(oai("OAI-PMH"), {f"{{{XSI_NS}}}schemaLocation": OAI_SCHEMA_LOCATION})

    #create proper ISO 8601 dateTime for GMT without milliseconds
    sub(root, "responseDate", format_datestamp(int(time.time())))
    sub(root, "request", config["base_endpoint_url"], **(request_attrs or {}))

    return root

#------------------------
#HELPER FUNCTIONS
#------------------------

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECOND_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

def parse_oai_date(value, bound):
    """Parse an OAI-PMH from/until value into (epoch seconds, granularity), or None if illegal.
    A day-granularity until value covers the whole day."""
    try:
        if DAY_RE.match(value):
            dt = datetime.datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
            if bound == "until":
                dt += datetime.timedelta(days=1, seconds=-1)
            return int(dt.timestamp()), "day"
        if SECOND_RE.match(value):
            dt = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
            return int(dt.timestamp()), "second"
    except (ValueError, OverflowError):
        pass
    return None

def format_datestamp(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))

def safe_join(components):
    """Join path components under DATA_DIR, rejecting anything that could escape it."""
    for c in components:
        if c in ("", ".", "..") or "/" in c or "\\" in c or "\0" in c:
            return None
    return os.path.join(DATA_DIR, *components)

def identifier_to_path(identifier):
    """Return the file path for an OAI identifier, or None if it is malformed or does not exist."""
    if not identifier.startswith(PREFIX + ":"):
        return None
    components = [decode_id_component(c) for c in identifier[len(PREFIX) + 1:].split(":")]
    if None in components:
        return None
    path = safe_join(components)
    if path is None:
        return None
    path += ".xml"
    return path if os.path.isfile(path) else None

#characters left unencoded in identifier components: RFC 3986 path characters, less ":", the separator
ID_SAFE = "!$&'()*+,;=@"

def encode_id_component(component):
    return urllib.parse.quote(component, safe=ID_SAFE)

def decode_id_component(component):
    """Decode one identifier component, or return None unless it is exactly what encode_id_component
    produces, so each record has a single identifier (e.g. "Log%20Cabin", never "Log Cabin" or "Log%20Cabi%6E")."""
    try:
        decoded = urllib.parse.unquote(component, errors="strict")
    except UnicodeDecodeError:
        return None
    return decoded if encode_id_component(decoded) == component else None

SETSPEC_UNSAFE_RE = re.compile(r"[^A-Za-z0-9\-_.!~*'()]")

#cached because set filtering checks every file on every page
@functools.lru_cache(maxsize=4096)
def directory_set(reldir):
    """Return the setSpec of a directory relative to DATA_DIR ("" for DATA_DIR itself)."""
    return ":".join(SETSPEC_UNSAFE_RE.sub("_", c) for c in reldir.split(os.sep) if c)

def describe(relpath):
    """Return (identifier, setSpec) for a path relative to DATA_DIR."""
    components = relpath[:-len(".xml")].split(os.sep)
    identifier = PREFIX + ":" + ":".join(encode_id_component(c) for c in components)
    return identifier, directory_set(os.path.dirname(relpath))

def load_metadata(relpath):
    """Parse a metadata record, logging and returning None if the file is missing or not well-formed XML,
    so that one bad file cannot break an entire ListRecords page."""
    try:
        return ET.parse(os.path.join(DATA_DIR, relpath)).getroot()
    except (ET.ParseError, OSError) as e:
        log.warning("skipping unreadable record %s: %s", relpath, e)
        return None

#------------------------
#METADATA FORMATS
#------------------------

def to_dplava(record):
    """The Digital Virginias record, verbatim."""
    return record

#elements carried in the ore:Aggregation, or dropped, rather than copied into the dpla:SourceResource
DPLA_MAP_SUPPRESSED = {q(EDM_NS, "isShownAt"), q(EDM_NS, "preview"), q(DCTERMS_NS, "rights"), q(DCTERMS_NS, "provenance")}
DCMI_TYPE_RE = re.compile(r"^(Collection|Dataset|Event|Image|Interactive Resource|Moving Image|Physical Object|Service|Software|Sound|Still Image|Text)$", re.IGNORECASE)

def to_dpla_map(record):
    """Transform a Digital Virginias record into DPLA MAP (RDF/XML). Raises if a required element
    (edm:isShownAt or dcterms:provenance) is missing."""
    rdf = ET.Element(q(RDF_NS, "RDF"))

    cho_uri = record.find(q(EDM_NS, "isShownAt")).text
    thumbnail = record.find(q(EDM_NS, "preview"))
    rights = record.find(q(DCTERMS_NS, "rights"))

    #ore:Aggregation
    aggregation = ET.SubElement(rdf, q(ORE_NS, "Aggregation"))
    ET.SubElement(aggregation, q(EDM_NS, "aggregatedCHO"), {q(RDF_NS, "resource"): cho_uri})
    ET.SubElement(aggregation, q(EDM_NS, "provider")).text = config["repository_name"]
    ET.SubElement(aggregation, q(EDM_NS, "dataProvider")).text = record.find(q(DCTERMS_NS, "provenance")).text

    web_resource = None
    if thumbnail is not None:
        ET.SubElement(aggregation, q(EDM_NS, "preview"), {q(RDF_NS, "resource"): thumbnail.text})

        #parse IIIF URLs
        if "default.jpg" in thumbnail.text:
            web_resource = ET.Element(q(EDM_NS, "WebResource"), {q(RDF_NS, "about"): thumbnail.text})
            iiif_url = "/".join(thumbnail.text.split("/")[0:-4])
            ET.SubElement(web_resource, q(SVCS_NS, "has_service"), {q(RDF_NS, "resource"): iiif_url})

    if rights is not None and re.match("^https?://", rights.text or ""):
        ET.SubElement(aggregation, q(EDM_NS, "rights"), {q(RDF_NS, "resource"): rights.text})

    #dpla:SourceResource metadata for cultural heritage object
    cho = ET.SubElement(rdf, q(DPLA_NS, "SourceResource"), {q(RDF_NS, "about"): cho_uri})

    for child in record:
        #special processing for certain XML elements
        if child.tag in (q(DCTERMS_NS, "created"), q(DCTERMS_NS, "date")):
            date_string = (child.text or "").strip()
            try:
                e = parse_edtf(date_string)
            except Exception:
                ET.SubElement(cho, q(DC_NS, "date")).text = date_string
            else:
                date = ET.SubElement(cho, q(DC_NS, "date"))
                time_span = ET.SubElement(date, q(EDM_NS, "TimeSpan"))
                ET.SubElement(time_span, q(EDM_NS, "begin")).text = str(struct_time_to_date(e.lower_strict()))
                ET.SubElement(time_span, q(EDM_NS, "end")).text = str(struct_time_to_date(e.upper_strict()))
        elif child.tag == q(DCTERMS_NS, "type"):
            #convert valid DCMI Types into URIs
            value = (child.text or "").strip()
            if DCMI_TYPE_RE.match(value):
                ET.SubElement(cho, q(DCTERMS_NS, "type"), {q(RDF_NS, "resource"): "http://purl.org/dc/dcmitype/" + value.title().replace(" ", "")})
            else:
                cho.append(child)
        elif child.tag == q(DCTERMS_NS, "medium"):
            #dcterms:medium is not part of DPLA MAP; convert to edm:hasType
            ET.SubElement(cho, q(EDM_NS, "hasType")).text = child.text
        elif child.tag in DPLA_MAP_SUPPRESSED:
            pass
        else:
            cho.append(child)

    if web_resource is not None:
        rdf.append(web_resource)

    return rdf

#metadataPrefix -> (schema, metadataNamespace, transformation of a parsed Digital Virginias record)
METADATA_FORMATS = {
    "dplava": ("http://dplava.lib.virginia.edu/dplava.xsd", DPLAVA_NS, to_dplava),
    "dpla_map": (None, DPLA_NS, to_dpla_map),
}

def disseminate(record, metadataPrefix, relpath):
    """Return the record in the requested format, or None (logged) if this record cannot be expressed in it."""
    try:
        return METADATA_FORMATS[metadataPrefix][2](record)
    except Exception as e:
        log.warning("cannot disseminate %s as %s: %r", relpath, metadataPrefix, e)
        return None

#------------------------
#RESUMPTION TOKENS
#------------------------

#resumptionTokens are opaque to harvesters: URL-safe base64 of the JSON harvest state
def encode_token(token):
    return base64.urlsafe_b64encode(json.dumps(token, separators=(",", ":")).encode()).decode().rstrip("=")

def decode_token(value):
    try:
        token = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if not (isinstance(token, dict)
                and isinstance(token.get("prefix"), str) and token["prefix"] in METADATA_FORMATS
                and isinstance(token.get("set"), str)
                and isinstance(token.get("from"), int)
                and isinstance(token.get("until"), int)
                and isinstance(token.get("after"), str)
                and isinstance(token.get("cursor"), int)):
            return None
        return token
    except ValueError:
        return None

#------------------------
#COMMAND LINE
#------------------------

def main():
    parser = argparse.ArgumentParser(description="Generate OAI-PMH responses from the command line for testing.")
    parser.add_argument("--verb", help="OAI-PMH verb parameter")
    parser.add_argument("--metadataPrefix", help="metadataPrefix parameter for ListIdentifiers/ListRecords/GetRecord")
    parser.add_argument("--set", "--setSpec", dest="set", help="set parameter for ListIdentifiers/ListRecords")
    parser.add_argument("--from", "--fromDate", dest="from_", help="from parameter for ListIdentifiers/ListRecords")
    parser.add_argument("--until", "--untilDate", dest="until", help="until parameter for ListIdentifiers/ListRecords")
    parser.add_argument("--resumptionToken", help="resumptionToken parameter for ListIdentifiers/ListRecords")
    parser.add_argument("--identifier", help="identifier parameter for GetRecord/ListMetadataFormats")
    ns = vars(parser.parse_args())

    args = {name.rstrip("_"): [value] for name, value in ns.items() if value is not None}
    print(serialize(handle_request(args)).decode("utf-8"))

if __name__ == "__main__":
    main()
