from __future__ import annotations

import httpx

from transducer_ingest.datasources.config import load_source_config
from transducer_ingest.datasources.connectors.soap_wsdl import SoapWsdlConnector

SAMPLE_GETUNITDATA_RESPONSE = """<?xml version='1.0' encoding='utf-8'?>
<soap:Envelope xmlns:soap='http://schemas.xmlsoap.org/soap/envelope/'
  xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance'
  xmlns:xsd='http://www.w3.org/2001/XMLSchema'>
  <soap:Body>
    <GetUnitDataResponse xmlns='https://romcomm.net/romrdi/'>
      <GetUnitDataResult>
        <xs:schema id='NewDataSet' xmlns=''
          xmlns:xs='http://www.w3.org/2001/XMLSchema'
          xmlns:msdata='urn:schemas-microsoft-com:xml-msdata'>
        </xs:schema>
        <diffgr:diffgram xmlns:msdata='urn:schemas-microsoft-com:xml-msdata'
          xmlns:diffgr='urn:schemas-microsoft-com:xml-diffgram-v1'>
          <DocumentElement xmlns=''>
            <Data diffgr:id='Data1' msdata:rowOrder='0'>
              <UnitIdent>00194D</UnitIdent>
              <UTC_Date>2011-07-26 13:28:03</UTC_Date>
              <lat>43.649776</lat>
              <long>-79.379486</long>
              <velocity>0.000</velocity>
              <heading>0.0</heading>
            </Data>
            <Data diffgr:id='Data2' msdata:rowOrder='1'>
              <UnitIdent>00194D</UnitIdent>
              <UTC_Date>2011-07-26 13:43:03</UTC_Date>
              <lat>43.649800</lat>
              <long>-79.379500</long>
              <velocity>0.100</velocity>
              <heading>10.0</heading>
            </Data>
          </DocumentElement>
        </diffgr:diffgram>
      </GetUnitDataResult>
    </GetUnitDataResponse>
  </soap:Body>
</soap:Envelope>"""


def _write_solsat_config(tmp_path):
    p = tmp_path / "solsat.yaml"
    p.write_text(
        """
version: 1
source:
  id: solsat-test
  name: SolSat Test
  enabled: true
endpoint:
  connector:
    type: soap_wsdl
    engine: python_zeep
    base_url: https://www.romcomm.net/romrdi/ROMws.asmx
    timeout_s: 10
    retry:
      max_attempts: 2
      backoff_s: 0
      retry_on: [500]
  auth:
    type: soap_args
    args:
      UserID: env:SOLINST_USER_ID
      Password: env:SOLINST_PASSWORD
  request:
    operation: GetUnitData
    args:
      UnitIdent: "00194D"
      StartDate: "{window.start}"
      EndDate: "{window.end}"
  response:
    format: soap_datatable
  cursor:
    type: timestamp
    key: solsat-test
  provenance:
    source_type: instrument_discrete
    location_code: SOLSAT-00194D
    default_timezone: UTC
transform:
  type: soap_datatable
  identity:
    source_event_key: "solsat:{source.id}:{request.operation}:{row.UTC_Date}"
    source_record_key: "solsat:{row.UnitIdent}:{row.UTC_Date}"
    observation_key: "solsat:{row.UnitIdent}:position:{row.UTC_Date}"
  target:
    kind: observation_result
""",
        encoding="utf-8",
    )
    return p


def test_soap_builds_request_args_and_redacts(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLINST_USER_ID", "u1")
    monkeypatch.setenv("SOLINST_PASSWORD", "p-secret")
    source = load_source_config(_write_solsat_config(tmp_path))

    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = request.content.decode("utf-8")
        seen["soap_action"] = request.headers.get("soapaction")
        return httpx.Response(
            200, text=SAMPLE_GETUNITDATA_RESPONSE, headers={"content-type": "text/xml"}
        )

    connector = SoapWsdlConnector(transport=httpx.MockTransport(handler))
    batch = connector.fetch(
        source,
        runtime={"window": {"start": "2026-04-01T00:00:00Z", "end": "2026-04-02T00:00:00Z"}},
    )

    assert batch.status_code == 200
    assert "GetUnitData" in seen["body"]
    assert "UserID" in seen["body"]
    assert ">u1<" in seen["body"]
    assert ">p-secret<" in seen["body"]  # in actual outgoing SOAP body (not logged)
    # request metadata must not contain secret values
    assert "p-secret" not in str(batch.request)
    assert "arg_names" in batch.request
    assert "Password" in batch.request["arg_names"]
    assert "u1" not in str(batch.request)


def test_soap_connection_test_uses_side_effect_free_ops(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLINST_USER_ID", "u1")
    monkeypatch.setenv("SOLINST_PASSWORD", "p-secret")
    source = load_source_config(_write_solsat_config(tmp_path))
    called = []

    def handler(request: httpx.Request):
        body = request.content.decode("utf-8")
        for op in ("CheckServiceStatus", "GetServerTime", "GetUnitData", "GetQueuedData"):
            if f"<{op}" in body or f":{op}" in body:
                called.append(op)
                break
        return httpx.Response(
            200,
            text=(
                "<?xml version='1.0'?>"
                "<soap:Envelope xmlns:soap='http://schemas.xmlsoap.org/soap/envelope/'>"
                "<soap:Body><CheckServiceStatusResponse xmlns='https://romcomm.net/romrdi/'>"
                "<CheckServiceStatusResult>OK</CheckServiceStatusResult>"
                "</CheckServiceStatusResponse></soap:Body></soap:Envelope>"
            ),
        )

    connector = SoapWsdlConnector(transport=httpx.MockTransport(handler))
    result = connector.test_connection(source)

    assert result["ok"] is True
    assert "GetQueuedData" not in called
    assert "GetUnitData" not in called
    assert all(op in {"CheckServiceStatus", "GetServerTime"} for op in called)


def test_getqueueddata_blocked_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLINST_USER_ID", "u1")
    monkeypatch.setenv("SOLINST_PASSWORD", "p-secret")
    p = _write_solsat_config(tmp_path)
    text = p.read_text(encoding="utf-8").replace(
        "operation: GetUnitData", "operation: GetQueuedData"
    )
    p.write_text(text, encoding="utf-8")
    source = load_source_config(p)
    connector = SoapWsdlConnector(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<ok/>"))
    )
    try:
        connector.fetch(source)
    except Exception as exc:
        assert "side-effectful" in str(exc)
        assert "allow_queue_drain" in str(exc)
    else:
        raise AssertionError("expected guardrail error")


def test_30_day_window_guard(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLINST_USER_ID", "u1")
    monkeypatch.setenv("SOLINST_PASSWORD", "p-secret")
    source = load_source_config(_write_solsat_config(tmp_path))
    connector = SoapWsdlConnector(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text=SAMPLE_GETUNITDATA_RESPONSE)
        )
    )
    try:
        connector.fetch(
            source,
            runtime={"window": {"start": "2026-01-01T00:00:00Z", "end": "2026-02-15T00:00:00Z"}},
        )
    except Exception as exc:
        assert "30 days" in str(exc)
    else:
        raise AssertionError("expected 30-day guard error")


def test_auth_lockout_message_redacted(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLINST_USER_ID", "u1")
    monkeypatch.setenv("SOLINST_PASSWORD", "p-secret")
    source = load_source_config(_write_solsat_config(tmp_path))
    fault_body = (
        "<?xml version='1.0'?><soap:Envelope xmlns:soap='http://schemas.xmlsoap.org/soap/envelope/'>"
        "<soap:Body><soap:Fault><faultcode>soap:Client</faultcode>"
        "<faultstring>Login failed for UserID u1 Password p-secret account locked</faultstring>"
        "</soap:Fault></soap:Body></soap:Envelope>"
    )
    connector = SoapWsdlConnector(
        transport=httpx.MockTransport(lambda r: httpx.Response(500, text=fault_body))
    )
    try:
        connector.fetch(
            source,
            runtime={"window": {"start": "2026-04-01T00:00:00Z", "end": "2026-04-02T00:00:00Z"}},
        )
    except Exception as exc:
        msg = str(exc)
        assert "p-secret" not in msg
        assert "u1" not in msg or "UserID" not in msg  # may be generic
        assert "authentication" in msg.lower() or "locked" in msg.lower()
    else:
        raise AssertionError("expected auth error")


def test_solsat_transform_maps_datatable_rows(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLINST_USER_ID", "u1")
    monkeypatch.setenv("SOLINST_PASSWORD", "p-secret")
    # build config
    p = _write_solsat_config(tmp_path)
    # test transform directly via runner components
    from transducer_ingest.datasources.config import load_source_config
    from transducer_ingest.datasources.runtime import RawBatch
    from transducer_ingest.datasources.transforms.soap_datatable import SoapDataTableTransform

    source = load_source_config(p)
    batch = RawBatch(
        source_id=source.id,
        connector_type="soap_wsdl",
        request={"url": source.endpoint.connector.base_url, "operation": "GetUnitData"},
        payload_bytes=SAMPLE_GETUNITDATA_RESPONSE.encode("utf-8"),
        content_type="text/xml",
        status_code=200,
        metadata={"operation": "GetUnitData", "sha256": "abc"},
    )
    out = SoapDataTableTransform().apply(source, batch)
    assert out.metadata["row_count"] == 2
    # 2 rows * 4 numeric fields
    assert out.metadata["record_count"] == 8
    params = {(r.parameter, r.observed_at) for r in out.records}
    assert ("LATITUDE", "2011-07-26T13:28:03+00:00") in params
    assert ("LONGITUDE", "2011-07-26T13:43:03+00:00") in params
