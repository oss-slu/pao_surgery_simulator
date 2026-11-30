"""Tests for GET /api/download_dicom/<upload_id> (ZIP of the upload folder)."""
from unittest.mock import patch
import zipfile
from io import BytesIO
from models import DicomFile


def test_download_invalid_upload_id(authenticated_client):
    response = authenticated_client.get("/api/download_dicom/..")

    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid upload ID"


def test_download_not_found(authenticated_client, tmp_path):
    authenticated_client.test_db.query.return_value.filter_by.return_value.order_by.return_value.all.return_value = []
    with patch("app.UPLOAD_FOLDER", str(tmp_path)):
        response = authenticated_client.get("/api/download_dicom/missing-id")

    assert response.status_code == 404
    assert response.get_json()["error"] == "Upload ID not found"


def test_download_success_zip(authenticated_client, tmp_path):
    upload_id = "dl-ok"
    authenticated_client.test_db.query.return_value.filter_by.return_value.order_by.return_value.all.return_value = [
        DicomFile(upload_id=upload_id, filename="slice.dcm", file_data=b"dummy-dicom")
    ]

    with patch("app.UPLOAD_FOLDER", str(tmp_path)):
        response = authenticated_client.get(f"/api/download_dicom/{upload_id}")

    assert response.status_code == 200
    assert response.mimetype == "application/zip"

    with zipfile.ZipFile(BytesIO(response.data)) as zf:
        assert "slice.dcm" in zf.namelist()
        assert zf.read("slice.dcm") == b"dummy-dicom"
