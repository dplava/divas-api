import base64, json, os, shutil, time
import xml.etree.ElementTree as ET

import pytest
import yaml

import generate_oai_xml as g  #only DATA_DIR is used, to point the endpoint at the fixtures
import webapp

#these tests exercise the HTTP interface against the OAI-PMH 2.0 specification
#(https://www.openarchives.org/OAI/openarchivesprotocol.html), not the implementation
OAI_NS = "http://www.openarchives.org/OAI/2.0/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
NS = {"oai": OAI_NS, "dplava": "http://dplava.lib.virginia.edu"}

with open(os.path.join(os.path.dirname(__file__), "..", "config.yaml")) as f:
    CONFIG = yaml.safe_load(f)
PREFIX = "oai:" + CONFIG["repository_domain"]

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "data")

#fixed modification times (UTC) so date filtering is deterministic
T_2020 = 1577880000  # 2020-01-01T12:00:00Z
T_2024 = 1717243200  # 2024-06-01T12:00:00Z


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    shutil.copytree(FIXTURES, d)
    os.utime(d / "vamve" / "06_01_008136.xml", (T_2020, T_2020))
    os.utime(d / "hsc" / "Antiphonary" / "10010578.xml", (T_2024, T_2024))
    monkeypatch.setattr(g, "DATA_DIR", str(d))
    return d


@pytest.fixture
def client(data_dir):
    return webapp.app.test_client()


def oai(client, method="get", **params):
    resp = getattr(client, method)("/oai", **({"query_string": params} if method == "get" else {"data": params}))
    assert resp.status_code == 200
    assert resp.mimetype in ("text/xml", "application/xml")
    root = ET.fromstring(resp.data)  # also proves the response is well-formed
    assert root.tag == f"{{{OAI_NS}}}OAI-PMH"
    return root


def error_code(root):
    err = root.find("oai:error", NS)
    return None if err is None else err.get("code")


def identifiers(root):
    return [e.text for e in root.iterfind(".//oai:header/oai:identifier", NS)]


# --- Identify --- #

def test_identify(client):
    root = oai(client, verb="Identify")
    ident = root.find("oai:Identify", NS)
    assert ident.findtext("oai:baseURL", namespaces=NS) == CONFIG["base_endpoint_url"]
    assert ident.findtext("oai:earliestDatestamp", namespaces=NS) == "2020-01-01T12:00:00Z"
    assert root.find("oai:request", NS).get("verb") == "Identify"


def test_identify_empty_data_dir(client, data_dir):
    shutil.rmtree(data_dir)
    data_dir.mkdir()
    root = oai(client, verb="Identify")
    assert root.find("oai:Identify/oai:earliestDatestamp", NS) is not None


def test_schema_location_points_at_oai_pmh_schema(client):
    root = oai(client, verb="Identify")
    assert root.get(f"{{{XSI_NS}}}schemaLocation").endswith("OAI-PMH.xsd")


# --- verb and argument errors --- #

@pytest.mark.parametrize("params", [{}, {"verb": "Bogus"}])
def test_bad_verb(client, params):
    root = oai(client, **params)
    assert error_code(root) == "badVerb"
    assert root.find("oai:request", NS).attrib == {}


def test_repeated_verb(client):
    resp = client.get("/oai?verb=Identify&verb=Identify")
    assert error_code(ET.fromstring(resp.data)) == "badVerb"


def test_repeated_argument(client):
    resp = client.get("/oai?verb=ListIdentifiers&metadataPrefix=dplava&metadataPrefix=dplava")
    assert error_code(ET.fromstring(resp.data)) == "badArgument"


@pytest.mark.parametrize("params", [
    {"verb": "ListIdentifiers"},                                        # missing metadataPrefix
    {"verb": "ListRecords", "metadataPrefix": "dplava", "bogus": "x"},  # illegal argument
    {"verb": "GetRecord", "metadataPrefix": "dplava"},                  # missing identifier
    {"verb": "Identify", "set": "vamve"},                               # Identify takes no arguments
    {"verb": "ListIdentifiers", "metadataPrefix": "dplava", "from": "yesterday"},
    {"verb": "ListIdentifiers", "metadataPrefix": "dplava", "from": "2020-13-01"},
    {"verb": "ListIdentifiers", "metadataPrefix": "dplava", "from": "2020-01-01", "until": "2024-01-01T00:00:00Z"},
])
def test_bad_argument(client, params):
    root = oai(client, **params)
    assert error_code(root) == "badArgument"
    assert root.find("oai:request", NS).attrib == {}


def test_cannot_disseminate_format(client):
    assert error_code(oai(client, verb="ListRecords", metadataPrefix="oai_dc")) == "cannotDisseminateFormat"


# --- from / until --- #

def test_from_until_filtering(client):
    root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", **{"from": "2024-01-01"})
    assert identifiers(root) == [f"{PREFIX}:hsc:Antiphonary:10010578"]

    root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", until="2020-01-01")
    assert identifiers(root) == [f"{PREFIX}:vamve:06_01_008136"], "day-granularity until should include the whole day"

    root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava",
               **{"from": "2020-01-01T12:00:00Z", "until": "2020-01-01T12:00:00Z"})
    assert identifiers(root) == [f"{PREFIX}:vamve:06_01_008136"]

    root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", **{"from": "2030-01-01"})
    assert error_code(root) == "noRecordsMatch"


def test_datestamps_are_utc_regardless_of_server_timezone(client, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set="vamve")
        assert root.findtext(".//oai:datestamp", namespaces=NS) == "2020-01-01T12:00:00Z"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


# --- sets --- #

def test_list_sets(client):
    root = oai(client, verb="ListSets")
    assert [e.text for e in root.iterfind(".//oai:setSpec", NS)] == ["hsc:Antiphonary", "vamve"]


@pytest.mark.parametrize("setspec,expected", [
    ("vamve", [f"{PREFIX}:vamve:06_01_008136"]),
    ("hsc:Antiphonary", [f"{PREFIX}:hsc:Antiphonary:10010578"]),
    ("hsc", [f"{PREFIX}:hsc:Antiphonary:10010578"]),  # parent set includes its collections
])
def test_set_filtering(client, setspec, expected):
    assert identifiers(oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set=setspec)) == expected


@pytest.mark.parametrize("setspec", ["nosuchorg", "..", "hsc:..:vamve", "../.."])
def test_unknown_or_unsafe_set(client, setspec):
    assert error_code(oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set=setspec)) == "noRecordsMatch"


# --- ListRecords / GetRecord --- #

def test_list_records_embeds_metadata(client):
    root = oai(client, verb="ListRecords", metadataPrefix="dplava")
    records = root.findall("oai:ListRecords/oai:record", NS)
    assert len(records) == 2
    for r in records:
        assert r.find("oai:metadata/dplava:mdRecord", NS) is not None


def test_list_records_skips_malformed_file(client, data_dir):
    (data_dir / "vamve" / "broken.xml").write_text("<mdRecord>")
    root = oai(client, verb="ListRecords", metadataPrefix="dplava")
    assert len(root.findall("oai:ListRecords/oai:record", NS)) == 2


def test_get_record(client):
    ident = f"{PREFIX}:hsc:Antiphonary:10010578"
    root = oai(client, verb="GetRecord", metadataPrefix="dplava", identifier=ident)
    record = root.find("oai:GetRecord/oai:record", NS)
    assert record.findtext("oai:header/oai:identifier", namespaces=NS) == ident
    assert record.findtext("oai:header/oai:setSpec", namespaces=NS) == "hsc:Antiphonary"
    assert record.find("oai:metadata/dplava:mdRecord", NS) is not None


@pytest.mark.parametrize("ident", [
    f"{PREFIX}:vamve:nope",
    f"{PREFIX}:..:..:etc:passwd",
    f"{PREFIX}:hsc:..:vamve:06_01_008136",
    "oai:example.org:vamve:06_01_008136",
    "vamve:06_01_008136",
])
def test_get_record_unknown_or_unsafe_identifier(client, ident):
    assert error_code(oai(client, verb="GetRecord", metadataPrefix="dplava", identifier=ident)) == "idDoesNotExist"


# --- names that are not legal in identifiers or setSpecs, as found in the partner repositories --- #

@pytest.fixture
def odd_names(data_dir):
    src = data_dir / "vamve" / "06_01_008136.xml"
    for relpath in ("wm/oai.digital.libraries.wm.edu node-200898.xml",
                    "vamve/DA_001657 ; DA_001658.xml",
                    "hsc/Log Cabin/10011110.xml"):
        (data_dir / relpath).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, data_dir / relpath)


ODD_IDENTIFIERS = {
    f"{PREFIX}:wm:oai.digital.libraries.wm.edu%20node-200898": "wm",
    f"{PREFIX}:vamve:DA_001657%20;%20DA_001658": "vamve",
    f"{PREFIX}:hsc:Log%20Cabin:10011110": "hsc:Log_Cabin",
}


def test_identifiers_and_setspecs_are_encoded(client, odd_names):
    root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava")
    headers = {h.findtext("oai:identifier", namespaces=NS): h.findtext("oai:setSpec", namespaces=NS)
               for h in root.iterfind(".//oai:header", NS)}
    for ident, setspec in ODD_IDENTIFIERS.items():
        assert headers[ident] == setspec
    assert not any(" " in i for i in headers)


@pytest.mark.parametrize("ident", ODD_IDENTIFIERS)
def test_get_record_with_encoded_identifier(client, odd_names, ident):
    root = oai(client, verb="GetRecord", metadataPrefix="dplava", identifier=ident)
    assert root.findtext(".//oai:header/oai:identifier", namespaces=NS) == ident


@pytest.mark.parametrize("ident", [
    f"{PREFIX}:hsc:Log Cabin:10011110",        # unencoded
    f"{PREFIX}:hsc:Log%20Cabin:1001111%30",    # needlessly encoded
    f"{PREFIX}:hsc:Log%20Cabin%3A10011110",    # encoded separator
    f"{PREFIX}:hsc:%2E%2E:vamve:06_01_008136",  # encoded traversal
    f"{PREFIX}:hsc%2F..%2Fvamve:06_01_008136",
    f"{PREFIX}:hsc:Log%ZZCabin:10011110",
    f"{PREFIX}:hsc:Log%FFCabin:10011110",      # not UTF-8
])
def test_non_canonical_identifier(client, odd_names, ident):
    assert error_code(oai(client, verb="GetRecord", metadataPrefix="dplava", identifier=ident)) == "idDoesNotExist"


def test_sets_with_odd_names(client, odd_names):
    root = oai(client, verb="ListSets")
    sets = {s.findtext("oai:setSpec", namespaces=NS): s.findtext("oai:setName", namespaces=NS)
            for s in root.iterfind(".//oai:set", NS)}
    assert sets["hsc:Log_Cabin"] == "hsc:Log Cabin"
    assert identifiers(oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set="hsc:Log_Cabin")) == \
        [f"{PREFIX}:hsc:Log%20Cabin:10011110"]
    assert error_code(oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set="hsc:Log Cabin")) == \
        "noRecordsMatch"


def test_list_metadata_formats(client):
    root = oai(client, verb="ListMetadataFormats")
    assert root.findtext(".//oai:metadataPrefix", namespaces=NS) == "dplava"
    root = oai(client, verb="ListMetadataFormats", identifier=f"{PREFIX}:vamve:nope")
    assert error_code(root) == "idDoesNotExist"


def test_post_request(client):
    root = oai(client, method="post", verb="ListIdentifiers", metadataPrefix="dplava", set="vamve")
    assert identifiers(root) == [f"{PREFIX}:vamve:06_01_008136"]


# --- paging --- #

@pytest.fixture
def big_set(data_dir):
    """250 records in 2024 plus 30 in 2020, all in one set."""
    src = data_dir / "vamve" / "06_01_008136.xml"
    coll = data_dir / "big"
    coll.mkdir()
    for i in range(280):
        dest = coll / f"item{i:04d}.xml"
        shutil.copy(src, dest)
        t = T_2024 if i < 250 else T_2020
        os.utime(dest, (t, t))
    return [f"{PREFIX}:big:item{i:04d}" for i in range(250)]


def harvest(client, **params):
    pages, root = [], oai(client, **params)
    while True:
        pages.append(root)
        token = root.find(".//oai:resumptionToken", NS)
        if token is None or not token.text:
            return pages
        root = oai(client, verb=params["verb"], resumptionToken=token.text)


def test_paging_preserves_set_and_dates(client, big_set):
    pages = harvest(client, verb="ListIdentifiers", metadataPrefix="dplava", set="big", **{"from": "2024-01-01"})
    assert len(pages) == 3
    got = [i for p in pages for i in identifiers(p)]
    assert got == big_set  # no 2020 items leaked in on later pages, no duplicates, stable order

    tokens = [p.find(".//oai:resumptionToken", NS) for p in pages]
    assert [t.get("cursor") for t in tokens] == ["0", "100", "200"]
    assert {t.get("completeListSize") for t in tokens} == {"250"}
    assert tokens[-1].text is None


def test_paging_list_records(client, big_set):
    pages = harvest(client, verb="ListRecords", metadataPrefix="dplava", set="big", **{"from": "2024-01-01"})
    assert sum(len(p.findall(".//oai:record", NS)) for p in pages) == 250


def test_paging_survives_file_change_mid_harvest(client, big_set, data_dir):
    first = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set="big", **{"from": "2024-01-01"})
    token = first.find(".//oai:resumptionToken", NS).text
    #an already-harvested item is modified after the harvest's until time and drops out of the list
    later = time.time() + 3600
    os.utime(data_dir / "big" / "item0005.xml", (later, later))
    second = oai(client, verb="ListIdentifiers", resumptionToken=token)
    assert identifiers(second)[0] == f"{PREFIX}:big:item0100"


@pytest.mark.parametrize("token", [
    "garbage",
    "vamve/100",
    base64.urlsafe_b64encode(json.dumps({"set": "big"}).encode()).decode(),
])
def test_bad_resumption_token(client, big_set, token):
    assert error_code(oai(client, verb="ListIdentifiers", resumptionToken=token)) == "badResumptionToken"


def test_resumption_token_is_exclusive(client, big_set):
    first = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", set="big")
    token = first.find(".//oai:resumptionToken", NS).text
    root = oai(client, verb="ListIdentifiers", metadataPrefix="dplava", resumptionToken=token)
    assert error_code(root) == "badArgument"


def test_list_sets_rejects_resumption_token(client):
    assert error_code(oai(client, verb="ListSets", resumptionToken="x")) == "badResumptionToken"

