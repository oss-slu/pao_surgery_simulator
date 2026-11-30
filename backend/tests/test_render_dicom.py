"""Tests for GET /api/render_dicom/<upload_id> (returns volume.vti bytes).

Success path mocks DICOM load + VTK writer so no real VTK/DICOM is required.
"""
from unittest.mock import patch, MagicMock

import numpy as np
from models import DicomFile


def test_render_invalid_upload_id(authenticated_client):
    response = authenticated_client.get("/api/render_dicom/..")

    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid upload ID"


def test_render_unknown_upload_id(authenticated_client, tmp_path):
    authenticated_client.test_db.query.return_value.filter_by.return_value.order_by.return_value.all.return_value = []
    with patch("app.UPLOAD_FOLDER", str(tmp_path)):
        response = authenticated_client.get("/api/render_dicom/missing-upload-id")

    assert response.status_code == 404
    assert response.get_json()["error"] == "Upload ID not found"


@patch("app.numpy_volume_to_vtk_image")
@patch("app.load_dicom_series_as_numpy")
@patch("app.vtk")
def test_render_success(mock_vtk, mock_load, mock_to_vtk, authenticated_client, tmp_path):
    upload_id = "abc123"
    authenticated_client.test_db.query.return_value.filter_by.return_value.order_by.return_value.all.return_value = [
        DicomFile(upload_id=upload_id, filename="slice.dcm", file_data=b"fake-dicom")
    ]

    volume = np.zeros((2, 4, 4), dtype=np.float32)
    spacing = (1.0, 1.0, 1.0)
    mock_load.return_value = (volume, spacing)
    mock_to_vtk.return_value = MagicMock()

    # Route writes volume.vti then send_from_directory; create the file on Write().
    writer = MagicMock()
    def _write_vti():
        output_path = writer.SetFileName.call_args.args[0]
        with open(output_path, "wb") as output:
            output.write(b"fake-vti")
    writer.Write.side_effect = _write_vti
    mock_vtk.vtkXMLImageDataWriter.return_value = writer

    with patch("app.UPLOAD_FOLDER", str(tmp_path)):
        response = authenticated_client.get(f"/api/render_dicom/{upload_id}")

    assert response.status_code == 200
    assert response.mimetype == "application/octet-stream"
    assert response.data == b"fake-vti"
