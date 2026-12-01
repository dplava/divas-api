import os, shutil
import xml.etree.ElementTree as ET

import pytest

import generate_oai_xml as g
import webapp

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "data")
NS = {"oai": g.OAI_NS, "rdf": g.RDF_NS, "ore": g.ORE_NS, "edm": g.EDM_NS, "dpla": g.DPLA_NS,
      "dc": g.DC_NS, "dcterms": g.DCTERMS_NS, "svcs": g.SVCS_NS}
IDENT = f"{g.PREFIX}:vamve:06_01_008136"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    shutil.copytree(FIXTURES, d)
    monkeypatch.setattr(g, "DATA_DIR", str(d))
    return d


@pytest.fixture
def client(data_dir):
    return webapp.app.test_client()


def get(client, **params):
    resp = client.get("/oai", query_string=params)
    assert resp.status_code == 200
    return ET.fromstring(resp.data)


def rewrite(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_list_metadata_formats_includes_dpla_map(client):
    root = get(client, verb="ListMetadataFormats")
    assert [e.text for e in root.iterfind(".//oai:metadataPrefix", NS)] == ["dplava", "dpla_map"]


def test_get_record_dpla_map(client):
    rdf = get(client, verb="GetRecord", metadataPrefix="dpla_map", identifier=IDENT).find(".//oai:metadata/rdf:RDF", NS)
    cho_uri = "http://cdm16829.contentdm.oclc.org/cdm/ref/collection/p16829coll42/id/168"

    agg = rdf.find("ore:Aggregation", NS)
    assert agg.find("edm:aggregatedCHO", NS).get(f"{{{g.RDF_NS}}}resource") == cho_uri
    assert agg.findtext("edm:provider", namespaces=NS) == g.config["repository_name"]
    assert agg.findtext("edm:dataProvider", namespaces=NS) == "George Washington's Mount Vernon"
    assert agg.find("edm:rights", NS).get(f"{{{g.RDF_NS}}}resource") == "http://rightsstatements.org/vocab/NKC/1.0/"

    cho = rdf.find("dpla:SourceResource", NS)
    assert cho.get(f"{{{g.RDF_NS}}}about") == cho_uri
    span = cho.find("dc:date/edm:TimeSpan", NS)
    assert (span.findtext("edm:begin", namespaces=NS), span.findtext("edm:end", namespaces=NS)) == ("1757-01-01", "1757-12-31")
    assert cho.find("dcterms:type", NS).get(f"{{{g.RDF_NS}}}resource") == "http://purl.org/dc/dcmitype/Image"
    assert cho.findtext("edm:hasType", namespaces=NS) == "Maps"
    #carried in the aggregation, not the source resource
    for tag in ("edm:isShownAt", "edm:preview", "dcterms:rights", "dcterms:provenance"):
        assert cho.find(tag, NS) is None
    assert rdf.find("edm:WebResource", NS) is None  #the thumbnail is not a IIIF image


def test_iiif_thumbnail_becomes_web_resource(client, data_dir):
    rewrite(data_dir / "vamve" / "06_01_008136.xml",
            "http://server16829.contentdm.oclc.org/cgi-bin/thumbnail.exe?CISOROOT=/p16829coll42&amp;CISOPTR=168",
            "https://iiif.example.org/iiif/2/abc/full/!200,200/0/default.jpg")
    rdf = get(client, verb="GetRecord", metadataPrefix="dpla_map", identifier=IDENT).find(".//rdf:RDF", NS)
    web = rdf.find("edm:WebResource", NS)
    assert web.get(f"{{{g.RDF_NS}}}about").endswith("default.jpg")
    assert web.find("svcs:has_service", NS).get(f"{{{g.RDF_NS}}}resource") == "https://iiif.example.org/iiif/2/abc"


def test_unparseable_date_is_kept_as_text(client, data_dir):
    rewrite(data_dir / "vamve" / "06_01_008136.xml", "<dcterms:created>1757</dcterms:created>",
            "<dcterms:created>sometime in the 1750s</dcterms:created>")
    cho = get(client, verb="GetRecord", metadataPrefix="dpla_map", identifier=IDENT).find(".//dpla:SourceResource", NS)
    assert cho.findtext("dc:date", namespaces=NS) == "sometime in the 1750s"


def test_record_that_cannot_be_transformed(client, data_dir):
    #without edm:isShownAt there is no URI for the cultural heritage object
    path = data_dir / "vamve" / "06_01_008136.xml"
    path.write_text("\n".join(l for l in path.read_text().splitlines() if "isShownAt" not in l))

    root = get(client, verb="GetRecord", metadataPrefix="dpla_map", identifier=IDENT)
    assert root.find("oai:error", NS).get("code") == "cannotDisseminateFormat"
    #still available verbatim
    assert get(client, verb="GetRecord", metadataPrefix="dplava", identifier=IDENT).find(".//oai:record", NS) is not None
    #skipped in ListRecords without breaking the page
    root = get(client, verb="ListRecords", metadataPrefix="dpla_map")
    assert [e.text for e in root.iterfind(".//oai:identifier", NS)] == [f"{g.PREFIX}:hsc:Antiphonary:10010578"]


def test_resumption_token_keeps_metadata_prefix(client, data_dir):
    src = data_dir / "vamve" / "06_01_008136.xml"
    for i in range(150):
        shutil.copy(src, data_dir / "vamve" / f"copy{i:03d}.xml")
    first = get(client, verb="ListRecords", metadataPrefix="dpla_map", set="vamve")
    token = first.findtext(".//oai:resumptionToken", namespaces=NS)
    second = get(client, verb="ListRecords", resumptionToken=token)
    records = second.findall(".//oai:record", NS)
    assert records and all(r.find("oai:metadata/rdf:RDF", NS) is not None for r in records)
