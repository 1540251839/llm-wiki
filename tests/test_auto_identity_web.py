from unittest.mock import Mock

from fastapi.testclient import TestClient

from researchwiki.web import create_app
from researchwiki.wiki.governance import GovernanceConflict


def test_restore_independence_uses_guarded_revisioned_governance_route(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    operation = Mock(return_value={"revision": 3})
    monkeypatch.setattr(app.state.entity_governance, "separate_automatic", operation)
    body = {"from_id": "method:one", "to_id": "method:two", "revision": 2}
    path = "/api/entities/separate-automatic"
    headers = {"X-RW-Config-Action": "1"}
    with TestClient(app) as client:
        assert client.post(path, json=body).status_code == 403
        assert client.post(path, json=body, headers={**headers, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.post(path, json={**body, "revision": -1}, headers=headers).status_code == 422
        operation.assert_not_called()
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 200 and response.json()["revision"] == 3
        operation.assert_called_once_with(**body)
        operation.side_effect = GovernanceConflict("资料已更新")
        assert client.post(path, json=body, headers=headers).status_code == 409
