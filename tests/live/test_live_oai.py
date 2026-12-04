"""OAI-PMH 2.0 protocol checks against a live endpoint, over HTTP.

    pip install pytest lxml
    OAI_BASE_URL=https://example.org/oai pytest tests/live

Without OAI_BASE_URL these tests are skipped, so a plain `pytest` run is unaffected.

Nothing here knows about the repository's contents: identifiers, sets and
metadata formats are discovered from the endpoint itself. Every response is
also validated against the official OAI-PMH.xsd (set OAI_XSD to a local copy,
otherwise it is downloaded once). Only the OAI-PMH envelope is checked: the
schema's strict wildcards are relaxed, so embedded metadata and description
blocks (oai_dc, oai-identifier, ...) are not validated against their own schemas. Only a handful of small requests are made;
OAI_MAX_PAGES (default 3) limits how far resumptionTokens are followed.
"""
import os
import re
import urllib.error
import urllib.parse
import urllib.request

import pytest

BASE_URL = os.environ.get("OAI_BASE_URL")
if not BASE_URL:
    pytest.skip("set OAI_BASE_URL to run the live checks", allow_module_level=True)
etree = pytest.importorskip("lxml.etree", reason="the live checks need lxml: pip install lxml")

MAX_PAGES = int(os.environ.get("OAI_MAX_PAGES", "3"))
XSD_URL = "https://www.openarchives.org/OAI/2.0/OAI-PMH.xsd"
OAI_NS = "http://www.openarchives.org/OAI/2.0/"
NS = {"oai": OAI_NS}
UNLIKELY_PREFIX = "no_such_format_xyz"

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECONDS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SETSPEC_RE = re.compile(r"^([A-Za-z0-9\-_.!~*'()])+(:[A-Za-z0-9\-_.!~*'()]+)*$")
URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:\S+$")


# --- plumbing --- #

def _load_schema():
    path = os.environ.get("OAI_XSD")
    if path:
        with open(path, "rb") as f:
            xsd = f.read()
    else:
        with urllib.request.urlopen(XSD_URL, timeout=60) as resp:
            xsd = resp.read()
    return etree.XMLSchema(etree.fromstring(xsd.replace(b'processContents="strict"', b'processContents="lax"')))


SCHEMA = _load_schema()


def fetch(query="", method="GET"):
    """Send a raw query string; return (status, content_type, body)."""
    if method == "GET":
        sep = "&" if "?" in BASE_URL else "?"
        req = urllib.request.Request(BASE_URL + (sep + query if query else ""))
    else:
        req = urllib.request.Request(BASE_URL, data=query.encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.headers.get_content_type(), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get_content_type(), e.read()


def oai(method="GET", raw=None, validate=True, **params):
    """Make a request and check what every OAI-PMH response must satisfy.

    validate=False skips the schema check. The discovery fixtures below use it, so that one
    schema problem (say, in Identify) is reported once by test_schema_valid instead of stopping
    every test that needs to know the granularity or a sample identifier.
    """
    query = raw if raw is not None else urllib.parse.urlencode(params)
    status, ctype, body = fetch(query, method)
    assert status == 200, f"HTTP {status} for {query!r}: {body[:300]!r}"
    assert ctype in ("text/xml", "application/xml"), f"content type {ctype} for {query!r}"
    root = etree.fromstring(body)  # also proves the response is well-formed
    assert root.tag == f"{{{OAI_NS}}}OAI-PMH"
    if validate and not SCHEMA.validate(root):
        codes = error_codes(root)
        pytest.fail(f"response to {query!r} is not valid OAI-PMH: {SCHEMA.error_log.last_error}"
                    + (f" (the response's error code: {', '.join(sorted(codes))})" if codes else ""))
    assert SECONDS_RE.match(root.findtext("oai:responseDate", namespaces=NS)), "responseDate must be UTC to the second"
    return root


def error_codes(root):
    return {e.get("code") for e in root.iterfind("oai:error", NS)}


def assert_error(root, *codes):
    got = error_codes(root)
    assert got & set(codes), f"expected error {codes}, got {got or 'no error'}"


def assert_bare_request(root):
    # spec 3.6: for badVerb / badArgument the request element carries no attributes
    assert dict(root.find("oai:request", NS).attrib) == {}


def headers(root):
    return root.findall(".//oai:header", NS)


def token_of(root):
    return root.find(".//oai:resumptionToken", NS)


# --- discovery (one request each, shared by all tests) --- #

@pytest.fixture(scope="module")
def identify():
    return oai(verb="Identify", validate=False).find("oai:Identify", NS)


@pytest.fixture(scope="module")
def granularity(identify):
    return identify.findtext("oai:granularity", namespaces=NS)


@pytest.fixture(scope="module")
def formats():
    root = oai(verb="ListMetadataFormats", validate=False)
    return [f.findtext("oai:metadataPrefix", namespaces=NS) for f in root.iterfind(".//oai:metadataFormat", NS)]


@pytest.fixture(scope="module")
def prefix(formats):
    return "oai_dc" if "oai_dc" in formats else formats[0]


@pytest.fixture(scope="module")
def first_page(prefix):
    root = oai(verb="ListIdentifiers", metadataPrefix=prefix, validate=False)
    assert not error_codes(root), f"ListIdentifiers returned {error_codes(root)}"
    return root


@pytest.fixture(scope="module")
def sample_header(first_page):
    live = [h for h in headers(first_page) if h.get("status") != "deleted"]
    assert live, "no non-deleted records on the first ListIdentifiers page"
    return live[0]


@pytest.fixture(scope="module")
def sample_id(sample_header):
    return sample_header.findtext("oai:identifier", namespaces=NS)


@pytest.fixture(scope="module")
def sets():
    root = oai(verb="ListSets", validate=False)
    if "noSetHierarchy" in error_codes(root):
        return None
    return root


# --- schema validity of ordinary responses --- #

@pytest.mark.parametrize("make", [
    lambda p, i: {"verb": "Identify"},
    lambda p, i: {"verb": "ListMetadataFormats"},
    lambda p, i: {"verb": "ListSets"},
    lambda p, i: {"verb": "ListIdentifiers", "metadataPrefix": p},
    lambda p, i: {"verb": "ListRecords", "metadataPrefix": p},
    lambda p, i: {"verb": "GetRecord", "metadataPrefix": p, "identifier": i},
], ids=["Identify", "ListMetadataFormats", "ListSets", "ListIdentifiers", "ListRecords", "GetRecord"])
def test_schema_valid(prefix, sample_id, make):
    oai(**make(prefix, sample_id))


# --- Identify --- #

def test_identify(identify, granularity):
    assert identify.findtext("oai:protocolVersion", namespaces=NS) == "2.0"
    assert identify.findtext("oai:baseURL", namespaces=NS).rstrip("/") == BASE_URL.rstrip("/"), \
        "baseURL should be the URL being harvested"
    assert granularity in ("YYYY-MM-DD", "YYYY-MM-DDThh:mm:ssZ")
    earliest = identify.findtext("oai:earliestDatestamp", namespaces=NS)
    assert (SECONDS_RE if "hh" in granularity else DAY_RE).match(earliest), \
        f"earliestDatestamp {earliest} does not match granularity {granularity}"
    assert identify.findtext("oai:deletedRecord", namespaces=NS) in ("no", "transient", "persistent")


def test_identify_rejects_arguments():
    root = oai(verb="Identify", metadataPrefix="oai_dc")
    assert_error(root, "badArgument")
    assert_bare_request(root)


# --- verb and argument errors --- #

@pytest.mark.parametrize("raw", ["", "verb=Bogus", "verb=identify", "verb=Identify&verb=Identify"])
def test_bad_verb(raw):
    root = oai(raw=raw)
    assert_error(root, "badVerb")
    assert_bare_request(root)


def test_repeated_argument(prefix):
    root = oai(raw=f"verb=ListIdentifiers&metadataPrefix={prefix}&metadataPrefix={prefix}")
    assert_error(root, "badArgument")
    assert_bare_request(root)


@pytest.mark.parametrize("make", [
    lambda p: {"verb": "ListIdentifiers"},                                  # missing metadataPrefix
    lambda p: {"verb": "ListRecords"},                                      # missing metadataPrefix
    lambda p: {"verb": "ListRecords", "metadataPrefix": p, "bogus": "x"},   # illegal argument
    lambda p: {"verb": "GetRecord", "metadataPrefix": p},                   # missing identifier
    lambda p: {"verb": "GetRecord", "identifier": "oai:x:y"},               # missing metadataPrefix
    lambda p: {"verb": "ListSets", "metadataPrefix": p},                    # illegal argument
    lambda p: {"verb": "ListMetadataFormats", "metadataPrefix": p},         # illegal argument
    lambda p: {"verb": "ListIdentifiers", "metadataPrefix": p, "from": "yesterday"},
    lambda p: {"verb": "ListIdentifiers", "metadataPrefix": p, "from": "2020-13-01"},
    lambda p: {"verb": "ListIdentifiers", "metadataPrefix": p, "until": "2020-02-30"},
    lambda p: {"verb": "ListIdentifiers", "metadataPrefix": p, "from": "2020-01-01T00:00:00"},  # no Z
    lambda p: {"verb": "ListIdentifiers", "metadataPrefix": p,                # mixed granularities
               "from": "2020-01-01", "until": "2024-01-01T00:00:00Z"},
], ids=["LI-no-prefix", "LR-no-prefix", "LR-illegal-arg", "GR-no-id", "GR-no-prefix", "LS-illegal-arg",
        "LMF-illegal-arg", "from-word", "from-month-13", "until-feb-30", "from-no-Z", "mixed-granularity"])
def test_bad_argument(prefix, make):
    root = oai(**make(prefix))
    assert_error(root, "badArgument")
    assert_bare_request(root)


def test_finer_granularity_than_supported(prefix, granularity):
    if granularity != "YYYY-MM-DD":
        pytest.skip("repository supports seconds")
    assert_error(oai(verb="ListIdentifiers", metadataPrefix=prefix, **{"from": "2020-01-01T00:00:00Z"}),
                 "badArgument")


@pytest.mark.parametrize("verb", ["ListIdentifiers", "ListRecords"])
def test_cannot_disseminate_format(verb):
    assert_error(oai(verb=verb, metadataPrefix=UNLIKELY_PREFIX), "cannotDisseminateFormat")


# --- ListMetadataFormats --- #

def test_oai_dc_is_supported(formats):
    # spec 3.4: "repositories must support" oai_dc
    assert "oai_dc" in formats


def test_list_metadata_formats_for_item(sample_id):
    root = oai(verb="ListMetadataFormats", identifier=sample_id)
    assert root.findall(".//oai:metadataFormat", NS)


def test_list_metadata_formats_unknown_item():
    assert_error(oai(verb="ListMetadataFormats", identifier="oai:no.such.repository:nothing-here"),
                 "idDoesNotExist")


# --- ListSets --- #

def test_list_sets(sets):
    if sets is None:
        pytest.skip("repository has no sets")
    specs = [s.findtext("oai:setSpec", namespaces=NS) for s in sets.iterfind(".//oai:set", NS)]
    assert specs, "ListSets returned no sets and no noSetHierarchy error"
    bad = [s for s in specs if not SETSPEC_RE.match(s)]
    assert not bad, f"setSpecs with characters the schema forbids: {bad[:5]}"
    assert len(specs) == len(set(specs)), "duplicate setSpecs"


def test_list_sets_bad_token():
    assert_error(oai(verb="ListSets", resumptionToken="certainly-not-a-real-token"), "badResumptionToken")


def test_set_filtering(sets, prefix):
    if sets is None:
        pytest.skip("repository has no sets")
    spec = sets.findtext(".//oai:set/oai:setSpec", namespaces=NS)
    root = oai(verb="ListIdentifiers", metadataPrefix=prefix, set=spec)
    if "noRecordsMatch" in error_codes(root):
        pytest.skip(f"first set {spec} is empty")
    live = [h for h in headers(root) if h.get("status") != "deleted"]  # deleted headers need not list sets
    if not live:
        pytest.skip(f"first page of set {spec} has only deleted records")
    for h in live:
        specs = [s.text for s in h.iterfind("oai:setSpec", NS)]
        assert any(s == spec or s.startswith(spec + ":") for s in specs), \
            f"{h.findtext('oai:identifier', namespaces=NS)} is not in set {spec}"


def test_unknown_set(prefix, sets):
    root = oai(verb="ListIdentifiers", metadataPrefix=prefix, set="no-such-set-xyz")
    assert_error(root, "noSetHierarchy" if sets is None else "noRecordsMatch")


# --- ListIdentifiers / ListRecords --- #

def test_headers(first_page, granularity):
    regex = SECONDS_RE if "hh" in granularity else DAY_RE
    for h in headers(first_page):
        ident = h.findtext("oai:identifier", namespaces=NS)
        assert URI_RE.match(ident), f"identifier {ident!r} is not a URI"
        stamp = h.findtext("oai:datestamp", namespaces=NS)
        assert regex.match(stamp), f"datestamp {stamp} does not match granularity {granularity}"


def test_no_records_in_far_future(prefix):
    assert_error(oai(verb="ListIdentifiers", metadataPrefix=prefix, **{"from": "2999-01-01"}), "noRecordsMatch")


def test_until_before_earliest(prefix, identify):
    # nothing can be dated before earliestDatestamp
    root = oai(verb="ListIdentifiers", metadataPrefix=prefix, until="1000-01-01")
    assert_error(root, "noRecordsMatch")


def test_date_range_is_respected(first_page, prefix, granularity):
    stamp = headers(first_page)[0].findtext("oai:datestamp", namespaces=NS)
    day = stamp[:10]
    root = oai(verb="ListIdentifiers", metadataPrefix=prefix, **{"from": day, "until": day})
    assert not error_codes(root), f"a record dated {stamp} exists but from=until={day} found none"
    for h in headers(root):
        assert h.findtext("oai:datestamp", namespaces=NS)[:10] == day


def test_list_records(prefix):
    root = oai(verb="ListRecords", metadataPrefix=prefix)
    records = root.findall(".//oai:record", NS)
    assert records
    for r in records:
        if r.find("oai:header", NS).get("status") != "deleted":
            assert r.find("oai:metadata", NS) is not None, "non-deleted record without metadata"


def test_post_matches_get(prefix):
    get = oai(verb="ListIdentifiers", metadataPrefix=prefix)
    post = oai(method="POST", verb="ListIdentifiers", metadataPrefix=prefix)
    ids = lambda r: [h.findtext("oai:identifier", namespaces=NS) for h in headers(r)]
    assert ids(get) == ids(post)


# --- GetRecord --- #

def test_get_record(prefix, sample_id):
    root = oai(verb="GetRecord", metadataPrefix=prefix, identifier=sample_id)
    assert not error_codes(root)
    rec = root.find("oai:GetRecord/oai:record", NS)
    assert rec.findtext("oai:header/oai:identifier", namespaces=NS) == sample_id
    assert rec.find("oai:metadata", NS) is not None
    req = root.find("oai:request", NS)
    assert req.get("verb") == "GetRecord" and req.get("identifier") == sample_id


def test_get_record_unknown_identifier(prefix):
    assert_error(oai(verb="GetRecord", metadataPrefix=prefix, identifier="oai:no.such.repository:nothing-here"),
                 "idDoesNotExist")


def test_get_record_unknown_format(sample_id):
    assert_error(oai(verb="GetRecord", metadataPrefix=UNLIKELY_PREFIX, identifier=sample_id),
                 "cannotDisseminateFormat")


# --- resumptionTokens --- #

def test_paging(first_page):
    tok = token_of(first_page)
    if tok is None or not tok.text:
        pytest.skip("result fits on one page")
    seen = [h.findtext("oai:identifier", namespaces=NS) for h in headers(first_page)]
    cursors = [tok.get("cursor")]
    for _ in range(MAX_PAGES - 1):
        if tok is None or not tok.text:
            break
        root = oai(verb="ListIdentifiers", resumptionToken=tok.text)
        assert not error_codes(root), f"token {tok.text!r} rejected: {error_codes(root)}"
        req = root.find("oai:request", NS)
        assert req.get("resumptionToken") == tok.text
        seen += [h.findtext("oai:identifier", namespaces=NS) for h in headers(root)]
        tok = token_of(root)
        if tok is not None:
            cursors.append(tok.get("cursor"))
    assert len(seen) == len(set(seen)), "the same identifier appeared on two pages"
    if all(c is not None for c in cursors):
        nums = [int(c) for c in cursors]
        assert nums == sorted(nums) and len(set(nums)) == len(nums), f"cursor did not advance: {nums}"


def test_resumption_token_is_exclusive(first_page, prefix):
    tok = token_of(first_page)
    if tok is None or not tok.text:
        pytest.skip("result fits on one page")
    root = oai(verb="ListIdentifiers", metadataPrefix=prefix, resumptionToken=tok.text)
    assert_error(root, "badArgument")
    assert_bare_request(root)


@pytest.mark.parametrize("verb", ["ListIdentifiers", "ListRecords"])
@pytest.mark.parametrize("token", ["garbage", "%%%", "eyJmb28iOiAiYmFyIn0="])  # last is base64 of {"foo": "bar"}
def test_bad_resumption_token(verb, token):
    assert_error(oai(verb=verb, resumptionToken=token), "badResumptionToken")
