import os
import json
import math
import tempfile
import zipfile
from io import BytesIO
from urllib.parse import urlsplit
from functools import wraps
from types import SimpleNamespace
import uuid
import pydicom 
import numpy as np 
import vtk 
from vtkmodules.util import numpy_support 
from PIL import Image 
from werkzeug.utils import secure_filename 
from werkzeug.security import generate_password_hash, check_password_hash

from flask import Flask, request, jsonify, send_file, g
from flask_cors import CORS
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from db import connect, initialize_db
from models import User, Dicom, DicomFile, Label, ScanHistory
from session_tokens import create_session, validate_session, renew_session, revoke_session, SessionAuthenticationError
from dotenv import load_dotenv
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from mailer import MailError, send_verification_email
from google_auth import (
    GoogleAuthConfigError,
    create_google_user,
    google_email_is_authoritative,
    is_unique_violation,
    verify_google_id_token,
)

load_dotenv()

def _require_secret_key():
    secret_key = os.environ.get("SECRET_KEY", "").strip()
    if not secret_key:
        raise RuntimeError(
            "SECRET_KEY is not set. Copy backend/.env.example to backend/.env and set SECRET_KEY."
        )
    return secret_key

app = Flask(__name__)
app.config["SECRET_KEY"] = _require_secret_key()

def _origin_from_url(value):
    parsed = urlsplit((value or "").strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""

ALLOWED_CORS_ORIGINS = {
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://oss-slu.github.io",
}
configured_frontend_origin = _origin_from_url(os.getenv("FRONTEND_URL"))
if configured_frontend_origin:
    ALLOWED_CORS_ORIGINS.add(configured_frontend_origin)
ALLOWED_CORS_ORIGINS.update(
    origin.strip().rstrip("/")
    for origin in os.getenv("CORS_ORIGINS", "").split(",")
    if origin.strip()
)

CORS(
    app,
    resources={r"/api/*": {
        "origins": sorted(ALLOWED_CORS_ORIGINS),
        "allow_headers": ["Content-Type", "Authorization"],
        "methods": ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"],
    }},
)

@app.after_request
def ensure_cors_headers(response):
    """Keep CORS headers on early auth/error responses as well as successes."""
    origin = request.headers.get("Origin", "").rstrip("/")
    if origin in ALLOWED_CORS_ORIGINS and "Access-Control-Allow-Origin" not in response.headers:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers.add("Vary", "Origin")
    if request.method == "OPTIONS" and origin in ALLOWED_CORS_ORIGINS:
        response.headers.setdefault(
            "Access-Control-Allow-Headers", "Content-Type, Authorization"
        )
        response.headers.setdefault(
            "Access-Control-Allow-Methods",
            "DELETE, GET, HEAD, OPTIONS, PATCH, POST, PUT",
        )
    return response

# Initialize database on startup
print("Initializing Database...")
print("="*50)
db_initialized = initialize_db()
if not db_initialized:
    print("\n WARNING: Database initialization failed. Application may not work correctly.\n")
else:
    print("\n Database ready\n")

UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), 'uploads')

def _request_session_token():
    data = request.get_json(silent=True)
    if isinstance(data, dict) and "session_token" in data:
        return data["session_token"]
    # Multipart uploads can carry the token in a JSON metadata form field.
    if request.mimetype == "multipart/form-data" and "metadata" in request.form:
        try:
            metadata = json.loads(request.form["metadata"])
        except (TypeError, ValueError):
            raise SessionAuthenticationError("SESSION_INVALID", "Invalid session metadata") from None
        if not isinstance(metadata, dict):
            raise SessionAuthenticationError("SESSION_INVALID", "Invalid session metadata")
        if "session_token" in metadata:
            return metadata["session_token"]
    # Existing GET clients can use cookies; write/POST operations require JSON.
    if request.method == "GET":
        return request.cookies.get("session_token")
    return None


def require_session(view):
    @wraps(view)
    def authenticated_view(*args, **kwargs):
        try:
            token = _request_session_token()
            with connect() as db:
                authenticated = validate_session(db, token)
        except SessionAuthenticationError as error:
            app.logger.warning("Session authentication failed with code %s", error.code)
            response = jsonify({"error": "Invalid or expired session", "code": error.code})
            response.headers["Cache-Control"] = "no-store"
            return response, 401
        except Exception:
            app.logger.exception("Failed to validate login session")
            return jsonify({"error": "Unable to validate session"}), 500
        g.authenticated_session = authenticated
        g.user_id = authenticated.user_id
        return view(*args, **kwargs)
    return authenticated_view

def require_scan_owner(view):
    """Run after require_session, before accessing a scan's files or labels."""
    @wraps(view)
    def owned_scan_view(*args, **kwargs):
        upload_id = kwargs.get("upload_id", kwargs.get("scan_id"))
        # Do not authorize one ID and then sanitize it into another file path.
        if not upload_id or upload_id != secure_filename(upload_id):
            return jsonify({"error": "Invalid upload ID"}), 400
        try:
            with connect() as db:
                scan = db.query(Dicom).filter_by(upload_id=upload_id).first()
                if scan is None:
                    return jsonify({"error": "Scan not found"}), 404
                if scan.user_id != g.user_id:
                    return jsonify({
                        "error": "You do not have access to this scan",
                        "code": "ACCESS_DENIED",
                    }), 403
        except Exception:
            app.logger.exception("Failed to verify scan ownership")
            return jsonify({"error": "Unable to verify scan ownership"}), 500
        return view(*args, **kwargs)
    return owned_scan_view
VERIFY_TOKEN_MAX_AGE = 24 * 60 * 60

def _verify_serializer():
    return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="email-verify")

def make_verification_token(user):
    return _verify_serializer().dumps({"uid": user.user_id, "email": user.user_email})

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() == 'dcm'

def read_patient_name(file_paths):
    """Read the first available patient name without decoding image pixels."""
    for file_path in file_paths:
        try:
            dataset = pydicom.dcmread(
                file_path, stop_before_pixels=True, specific_tags=["PatientName"]
            )
            raw_name = str(getattr(dataset, "PatientName", "") or "")
            patient_name = " ".join(raw_name.replace("^", " ").split())
            if patient_name:
                return patient_name[:255]  # Truncate to 255 characters
        except Exception:
            # Missing or unreadable metadata must not fail a successful upload.
            continue
    return "patient_name"

def read_patient_name_from_bytes(file_data):
    """Read the first available patient name from database-backed DICOM bytes."""
    for data in file_data:
        try:
            dataset = pydicom.dcmread(
                BytesIO(data), stop_before_pixels=True, specific_tags=["PatientName"]
            )
            raw_name = str(getattr(dataset, "PatientName", "") or "")
            patient_name = " ".join(raw_name.replace("^", " ").split())
            if patient_name:
                return patient_name[:255]
        except Exception:
            continue
    return "patient_name"

def materialize_dicom_files(file_records):
    """Write database-backed DICOM bytes to a temporary directory for pydicom/VTK."""
    temp_dir = tempfile.TemporaryDirectory()
    for record in file_records:
        with open(os.path.join(temp_dir.name, record.filename), "wb") as output:
            output.write(record.file_data)
    return temp_dir

@app.route("/api/signup", methods=["POST"])
def user_signup():
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data:
            return jsonify({"error": "Missing data"}), 400
    
        user_name = data.get("user_name")
        if not isinstance(user_name, str) or not user_name.strip():
            return jsonify({"error": "Invalid username"}), 400
        
        user_email = data.get("user_email")
        if not isinstance(user_email, str) or "@" not in user_email:
            return jsonify({"error": "Invalid email"}), 400
        
        user_organization = data.get("user_organization") or ""
        
        user_password = data.get("user_password")
        if not isinstance(user_password, str) or len(user_password) < 6 or len(user_password) > 255:
            return jsonify({"error": "Invalid password"}), 400
        user_password = generate_password_hash(user_password)
        with connect() as db:
            existing_user = db.query(User).filter_by(user_name = user_name).first()
            if existing_user:
                return jsonify({"error": "Username has been used"}), 400
            
            existing_email = db.query(User).filter_by(user_email=user_email).first()
            if existing_email:
                return jsonify({"error": "Email has been used"}), 400

            new_user = User( user_name=user_name, user_email=user_email, user_verified=False, user_organization=user_organization, user_password=user_password)
            db.add(new_user)
            db.flush()
            # Capture before session closes; commit happens when this block exits.
            user_id = new_user.user_id
            mail_to = new_user.user_email

        try:
            token = make_verification_token(
                SimpleNamespace(user_id=user_id, user_email=mail_to)
            )
            send_verification_email(mail_to, token)
        except MailError:
            app.logger.exception("Failed to send verification email after signup")
            return jsonify({
                "message": (
                    "Account created, but the verification email could not be sent. "
                    "You can request another verification email."
                ),
                "id": user_id,
            }), 201

        return jsonify({
            "message": (
                "Account created. Please verify your email. "
                "A verification email has been sent."
            ),
            "id": user_id,
        }), 201
    
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/login", methods=["POST"])
def user_login():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Missing data"}), 400

    user_email = data.get("user_email") or data.get("email")
    user_password = data.get("user_password") or data.get("password")

    if not user_email:
        return jsonify({"error": "Missing Email"}), 400

    if not user_password:
        return jsonify({"error": "Missing Password"}), 400

    try:
        with connect() as db:
            user = db.query(User).filter_by(user_email=user_email).first()
            if not user:
                return jsonify({"error": "Invalid email"}), 401

            # Google-only accounts have NULL password; reject password login without raising.
            if not user.user_password or not check_password_hash(
                user.user_password, user_password
            ):
                return jsonify({"error": "Invalid password"}), 401

            if not user.user_verified:
                return jsonify({
                    "error": "Email verification required",
                    "code": "EMAIL_NOT_VERIFIED",
                }), 403

            session = create_session(db, user.user_id)
            response_data = {
                "message": "Login successful",
                "user_id": user.user_id,
                "user_name": user.user_name,
                "session_token": session.token,
                "issued_at": int(session.issued_at.timestamp()),
                "expires_at": int(session.expires_at.timestamp()),
            }

        response = jsonify(response_data)
        response.headers["Cache-Control"] = "no-store"
        return response, 200
    except Exception:
        app.logger.exception("Failed to create login session")
        return jsonify({"error": "Unable to create login session"}), 500


def _google_login_response(user, session):
    response = jsonify({
        "message": "Login successful",
        "user_id": user.user_id,
        "user_name": user.user_name,
        "session_token": session.token,
        "issued_at": int(session.issued_at.timestamp()),
        "expires_at": int(session.expires_at.timestamp()),
    })
    response.headers["Cache-Control"] = "no-store"
    return response, 200


def _email_not_verified_response():
    return jsonify({
        "error": "Email verification required",
        "code": "EMAIL_NOT_VERIFIED",
    }), 403


@app.route("/api/auth/google", methods=["POST"])
def google_auth():
    """Authenticate with a Google Identity Services ID token (never stored)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Missing data"}), 400

    credential = data.get("credential") or data.get("id_token")
    if not isinstance(credential, str) or not credential.strip():
        return jsonify({"error": "Missing Google credential"}), 400

    try:
        idinfo = verify_google_id_token(credential.strip())
    except GoogleAuthConfigError:
        app.logger.error("Google sign-in rejected: GOOGLE_CLIENT_ID is not configured")
        return jsonify({"error": "Google sign-in is unavailable"}), 503
    except Exception:
        # Token material must never be logged.
        app.logger.warning("Google ID token verification failed")
        return jsonify({"error": "Invalid Google credential"}), 401

    google_sub = idinfo.get("sub")
    email = idinfo.get("email")
    if not isinstance(google_sub, str) or not google_sub:
        return jsonify({"error": "Invalid Google credential"}), 401
    if not isinstance(email, str) or "@" not in email:
        return jsonify({"error": "Invalid Google credential"}), 401

    authoritative = google_email_is_authoritative(idinfo)
    pending_verification_email = None

    # Retry once if a concurrent request wins the unique(google_sub|email) race.
    for attempt in range(2):
        try:
            with connect() as db:
                user = db.query(User).filter_by(google_sub=google_sub).first()
                if user is None:
                    email_owner = db.query(User).filter_by(user_email=email).first()
                    if email_owner is not None:
                        # Never auto-link by email; do not reveal account internals.
                        return jsonify({
                            "error": (
                                "Unable to sign in with Google for this email. "
                                "Sign in with your existing password instead."
                            ),
                            "code": "ACCOUNT_CONFLICT",
                        }), 409

                    user = create_google_user(
                        db,
                        google_sub=google_sub,
                        email=email,
                        verified=authoritative,
                    )
                    if not user.user_verified:
                        pending_verification_email = (
                            user.user_id,
                            user.user_email,
                        )

                if not user.user_verified:
                    # Commit any new unverified account before leaving the block.
                    break

                session = create_session(db, user.user_id)
                return _google_login_response(user, session)
        except IntegrityError as exc:
            if attempt == 0 and is_unique_violation(exc):
                continue
            app.logger.exception("Failed to complete Google authentication")
            return jsonify({"error": "Unable to create login session"}), 500
        except Exception:
            app.logger.exception("Failed to complete Google authentication")
            return jsonify({"error": "Unable to create login session"}), 500

    if pending_verification_email is not None:
        user_id, mail_to = pending_verification_email
        try:
            token = make_verification_token(
                SimpleNamespace(user_id=user_id, user_email=mail_to)
            )
            send_verification_email(mail_to, token)
        except MailError:
            app.logger.exception(
                "Failed to send verification email after Google sign-in"
            )
        return _email_not_verified_response()

    # Existing Google account that still needs email verification.
    return _email_not_verified_response()


@app.route("/api/verify_email", methods=["POST"])
def verify_email():
    data = request.get_json(silent=True)
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        return jsonify({"error": "Missing token"}), 400

    try:
        payload = _verify_serializer().loads(token, max_age=VERIFY_TOKEN_MAX_AGE)
    except SignatureExpired:
        return jsonify({
            "error": "Verification link has expired",
            "code": "token_expired",
        }), 400
    except BadSignature:
        return jsonify({
            "error": "Invalid verification link",
            "code": "token_invalid",
        }), 400

    if not isinstance(payload, dict):
        return jsonify({
            "error": "Invalid verification link",
            "code": "token_invalid",
        }), 400

    try:
        with connect() as db:
            user = db.query(User).filter_by(user_id=payload.get("uid")).first()
            if not user or user.user_email != payload.get("email"):
                return jsonify({
                    "error": "Invalid verification link",
                    "code": "token_invalid",
                }), 400
            user.user_verified = True
        return jsonify({"message": "Email verified"}), 200
    except Exception:
        app.logger.exception("Failed to verify email")
        return jsonify({"error": "An internal error has occurred"}), 500


@app.route("/api/resend_verification", methods=["POST"])
def resend_verification():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Missing data"}), 400

    email = data.get("email")
    if not isinstance(email, str) or not email.strip():
        return jsonify({"error": "Missing email"}), 400
    email = email.strip()

    generic_message = {
        "message": (
            "If an unverified account exists for that email, "
            "a verification email has been sent."
        )
    }

    try:
        with connect() as db:
            user = db.query(User).filter_by(user_email=email).first()
            if not user:
                return jsonify(generic_message), 200
            if user.user_verified:
                return jsonify({"message": "Account is already verified"}), 200

            token = make_verification_token(user)
            send_verification_email(user.user_email, token)
        return jsonify(generic_message), 200
    except MailError:
        app.logger.exception("Failed to send verification email")
        return jsonify({"error": "Unable to send verification email"}), 500
    except Exception:
        app.logger.exception("Failed to resend verification email")
        return jsonify({"error": "An internal error has occurred"}), 500


@app.route("/api/logout", methods=["POST"])
def user_logout():
    try:
        token = _request_session_token()
        with connect() as db:
            revoke_session(db, token)
        response = jsonify({"message": "Logged out successfully"})
        response.headers["Cache-Control"] = "no-store"
        return response, 200
    except SessionAuthenticationError as error:
        safe_errors = {
            "SESSION_REQUIRED": "Session token is required",
            "SESSION_INVALID": "Invalid session token",
            "SESSION_EXPIRED": "Session token expired",
        }
        response = jsonify({
            "error": safe_errors.get(error.code, "Authentication failed"),
            "code": error.code
        })
        response.headers["Cache-Control"] = "no-store"
        return response, 401
    except Exception:
        app.logger.exception("Failed to revoke login session")
        return jsonify({"error": "Unable to log out"}), 500


@app.route("/api/session/refresh", methods=["POST"])
def refresh_session():
    try:
        token = _request_session_token()
        with connect() as db:
            session = renew_session(db, token)
            response_data = {
                "session_token": session.token,
                "issued_at": int(session.issued_at.timestamp()),
                "expires_at": int(session.expires_at.timestamp()),
            }

        response = jsonify(response_data)
        response.headers["Cache-Control"] = "no-store"
        return response, 200
    except SessionAuthenticationError as error:
        safe_errors = {
            "SESSION_REQUIRED": "Session token is required",
            "SESSION_INVALID": "Invalid session token",
            "SESSION_EXPIRED": "Session token expired",
        }
        response = jsonify({
            "error": safe_errors.get(error.code, "Authentication failed"),
            "code": error.code
        })
        response.headers["Cache-Control"] = "no-store"
        return response, 401
    except Exception:
        app.logger.exception("Failed to renew login session")
        return jsonify({"error": "Unable to renew session"}), 500
              
@app.route("/api/users/<int:user_id>/scans", methods=["GET", "POST"])
@require_session
def list_user_scans(user_id):
    """List database uploads and saved DICOM filenames for the requested user."""
    if user_id != g.user_id:
        return jsonify({
            "error": "You do not have access to this user's scans",
            "code": "ACCESS_DENIED",
        }), 403

    try:
        with connect() as db:
            if db.query(User).filter_by(user_id=user_id).first() is None:
                return jsonify({"error": "User not found"}), 404

            uploads = (
                db.query(Dicom)
                .filter_by(user_id=g.user_id)
                .order_by(Dicom.upload_date.desc(), Dicom.upload_id.asc())
                .all()
            )
            scans = []
            for upload in uploads:
                file_records = (
                    db.query(DicomFile)
                    .filter_by(upload_id=upload.upload_id)
                    .order_by(DicomFile.filename.asc())
                    .all()
                )
                files = [record.filename for record in file_records]

                if upload.patient_name is None:
                    patient_name = read_patient_name_from_bytes(
                        [record.file_data for record in file_records]
                    )
                    # A concurrent rename must win over metadata recovery.
                    db.query(Dicom).filter(
                        Dicom.upload_id == upload.upload_id,
                        Dicom.patient_name.is_(None),
                    ).update({Dicom.patient_name: patient_name}, synchronize_session=False)
                    db.refresh(upload)

                scans.append({
                    "upload_id": upload.upload_id,
                    "user_id": upload.user_id,
                    "upload_date": upload.upload_date.isoformat() if upload.upload_date else None,
                    "patient_name": upload.patient_name,
                    "files": files,
                })

        return jsonify(scans), 200
    except Exception:
        app.logger.exception("Failed to list user scans")
        return jsonify({"error": "Failed to list user scans"}), 500

@app.route("/api/scans/<scan_id>", methods=["PATCH"])
@require_session
@require_scan_owner
def rename_scan_patient(scan_id):
    data = request.get_json(silent=True)
    patient_name = data.get("patient_name") if isinstance(data, dict) else None
    if not isinstance(patient_name, str) or not 1 <= len(patient_name.strip()) <= 255:
        return jsonify({"error": "Patient name must contain 1 to 255 characters"}), 400
    patient_name = patient_name.strip()

    try:
        with connect() as db:
            scan = db.query(Dicom).filter_by(upload_id=scan_id, user_id=g.user_id).first()
            if scan is None:
                return jsonify({"error": "Scan not found"}), 404
            scan.patient_name = patient_name
        return jsonify({"upload_id": scan_id, "patient_name": patient_name}), 200
    except Exception:
        app.logger.exception("Failed to save patient name")
        return jsonify({"error": "Unable to save patient name"}), 500


def _dicom_slice_sort_key(item):
    fname, ds = item
    position = getattr(ds, "ImagePositionPatient", None)
    # Prefer DICOM slice metadata; fall back to filename only if metadata is missing.
    values = (
        position[2] if position is not None and len(position) > 2 else None,
        getattr(ds, "SliceLocation", None),
        getattr(ds, "InstanceNumber", None),
    )
    for priority, value in enumerate(values):
        if value is not None:
            try:
                return (priority, float(value), fname)
            except (TypeError, ValueError):
                pass
    return (len(values), fname)

def load_dicom_series_as_numpy(dicom_dir):
    """Loads a directory of DICOM files into a 3D numpy array."""
    files = sorted(f for f in os.listdir(dicom_dir) if f.lower().endswith(".dcm"))
    if not files:
        raise RuntimeError("No .dcm files found in directory")

    slices = [(fname, pydicom.dcmread(os.path.join(dicom_dir, fname))) for fname in files]
    slices.sort(key=_dicom_slice_sort_key)

    volume_slices = []
    spacing = (1.0, 1.0, 1.0) 

    for idx, (fname, ds) in enumerate(slices):
        if not hasattr(ds, "pixel_array"):
            raise RuntimeError(f"DICOM file has no pixel data: {fname}")

        arr = ds.pixel_array.astype(np.float32)
        
        slope = float(getattr(ds, "RescaleSlope", 1.0))
        intercept = float(getattr(ds, "RescaleIntercept", 0.0))
        arr = arr * slope + intercept

        volume_slices.append(arr)
        
        if idx == 0:
            pixel_spacing = getattr(ds, "PixelSpacing", [1.0, 1.0])
            sx = float(pixel_spacing[1])
            sy = float(pixel_spacing[0])
            sz = float(getattr(ds, "SliceThickness", 1.0))
            spacing = (sx, sy, sz)
    
    volume = np.stack(volume_slices, axis=0)  
    return volume, spacing

def numpy_volume_to_vtk_image(volume: np.ndarray, spacing):
    """Convert a 3D numpy volume (Z, Y, X) to vtkImageData."""
    num_slices, rows, cols = volume.shape

    image_data = vtk.vtkImageData()
    image_data.SetDimensions(int(cols), int(rows), int(num_slices))
    image_data.SetSpacing(float(spacing[0]), float(spacing[1]), float(spacing[2]))

    flat = volume.ravel(order="C")
    vtk_array = numpy_support.numpy_to_vtk(
        flat, deep=True, array_type=vtk.VTK_FLOAT
    )
    vtk_array.SetName("Scalars")
    image_data.GetPointData().SetScalars(vtk_array)

    return image_data

@app.route("/api/upload_dicom", methods=["POST"])
@require_session
def upload_dicom():
    if "files" not in request.files:
        return jsonify({"error": "No files part"}), 400

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files uploaded"}), 400
    
    # Ownership comes exclusively from the validated session.
    user_id = g.user_id

    upload_id = str(uuid.uuid4())

    saved_any = False
    saved_files = []
    filenames = set()
    for f in files:
        if f and allowed_file(f.filename):
            filename = secure_filename(f.filename)
            if not filename or filename in filenames:
                continue
            file_data = f.read()
            if not file_data:
                continue
            filenames.add(filename)
            saved_files.append((filename, file_data))
            saved_any = True

    if not saved_any:
        return jsonify({"error": "No valid .dcm files uploaded"}), 400
    
    try:
        patient_name = read_patient_name_from_bytes(
            [file_data for _, file_data in saved_files]
        )
        with connect() as db:
            new_upload = Dicom(upload_id=upload_id, user_id=user_id, patient_name=patient_name)
            db.add(new_upload)
            db.flush()
            db.add_all([
                DicomFile(upload_id=upload_id, filename=filename, file_data=file_data)
                for filename, file_data in saved_files
            ])
        return jsonify({
            "message": "Files uploaded",
            "upload_id": upload_id,
            "patient_name": patient_name,
        }), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _label_response(label):
    return {
        "label_id": label.label_id,
        "name": label.name,
        "description": label.description,
        "coordinates": {"x": label.x, "y": label.y, "z": label.z},
        "body_part_id": label.body_part_id,
        "scan_2d_id": label.scan_2d_id,
        "scan_3d_id": label.scan_3d_id,
        "scan_id": label.scan_id,
        "visible": label.visible,
    }

def _parse_coordinates(data):
    coordinates = data.get("coordinates")
    if not isinstance(coordinates, dict):
        return None
    try:
        return tuple(float(coordinates[axis]) for axis in ("x", "y", "z"))
    except (KeyError, TypeError, ValueError):
        return None

@app.route("/api/scans/<scan_id>/labels", methods=["POST"])
@require_session
@require_scan_owner
def create_label(scan_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Missing data"}), 400

    batch = "labels" in data
    label_data = data.get("labels") if batch else [data]
    if not isinstance(label_data, list) or not label_data:
        return jsonify({"error": "Labels must be a non-empty list"}), 400

    parsed_labels = []
    for index, item in enumerate(label_data):
        if not isinstance(item, dict):
            return jsonify({"error": f"Label {index + 1} must be an object"}), 400
        name = item.get("name")
        coordinates = _parse_coordinates(item)
        if not isinstance(name, str) or not name.strip():
            return jsonify({"error": f"Label {index + 1}: name is required"}), 400
        if coordinates is None:
            return jsonify({
                "error": (
                    f"Label {index + 1}: coordinates must include numeric "
                    "x, y, and z values"
                )
            }), 400
        parsed_labels.append((item, name.strip(), coordinates))

    try:
        with connect() as db:
            scan = db.query(Dicom).filter_by(upload_id=scan_id).first()
            if not scan:
                return jsonify({"error": "Scan not found"}), 404
            labels = [
                Label(
                    name=name,
                    description=item.get("description") or "",
                    x=coordinates[0],
                    y=coordinates[1],
                    z=coordinates[2],
                    body_part_id=item.get("body_part_id"),
                    scan_2d_id=item.get("scan_2d_id"),
                    scan_3d_id=item.get("scan_3d_id") or scan_id,
                    scan_id=scan_id,
                    visible=item.get("visible", True),
                )
                for item, name, coordinates in parsed_labels
            ]
            if batch:
                db.add_all(labels)
                db.flush()
                return jsonify({"labels": [_label_response(label) for label in labels]}), 201

            db.add(labels[0])
            db.flush()
            return jsonify(_label_response(labels[0])), 201
    except Exception:
        app.logger.exception("Failed to create label for scan_id=%s", scan_id)
        return jsonify({"error": "An internal error has occurred"}), 500

@app.route("/api/scans/<scan_id>/labels", methods=["GET"])
@app.route("/api/scans/<scan_id>/labels/list", methods=["POST"])
@require_session
@require_scan_owner
def list_labels(scan_id):
    try:
        with connect() as db:
            labels = db.query(Label).filter_by(scan_id=scan_id).all()
            return jsonify({"scan_id": scan_id, "labels": [_label_response(label) for label in labels]}), 200
    except Exception:
        app.logger.exception("Failed to list labels for scan_id=%s", scan_id)
        return jsonify({"error": "An internal error has occurred"}), 500

@app.route("/api/scans/<scan_id>/labels/<int:label_id>/toggle", methods=["PATCH"])
@require_session
@require_scan_owner
def toggle_label(scan_id, label_id):
    try:
        with connect() as db:
            label = db.query(Label).filter_by(scan_id=scan_id, label_id=label_id).first()
            if not label:
                return jsonify({"error": "Label not found"}), 404
            label.visible = not label.visible
            db.flush()
            return jsonify(_label_response(label)), 200
    except Exception:
        app.logger.exception("Failed to toggle label visibility for scan_id=%s, label_id=%s", scan_id, label_id)
        return jsonify({"error": "An internal error has occurred"}), 500

MAX_HISTORY_ACTIONS = 500
MAX_STROKE_POINTS = 10_000


def _history_response(history, scan_id):
    if history is None:
        return {
            "scan_id": scan_id,
            "revision": 0,
            "cursor": 0,
            "actions": [],
        }
    return {
        "scan_id": scan_id,
        "revision": history.revision,
        "cursor": history.cursor,
        "actions": history.actions if isinstance(history.actions, list) else [],
    }


def _is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _parse_vector3(value, field_name):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None, f"{field_name} must be a length-3 numeric array"
    try:
        vector = [float(component) for component in value]
    except (TypeError, ValueError):
        return None, f"{field_name} must be a length-3 numeric array"
    if not all(math.isfinite(component) for component in vector):
        return None, f"{field_name} must contain finite numbers"
    return vector, None


def _validate_cut_action(action, index):
    prefix = f"Action {index + 1}"
    start, error = _parse_vector3(action.get("start"), f"{prefix}: start")
    if error:
        return None, error
    end, error = _parse_vector3(action.get("end"), f"{prefix}: end")
    if error:
        return None, error
    depth_direction, error = _parse_vector3(
        action.get("depthDirection"), f"{prefix}: depthDirection"
    )
    if error:
        return None, error

    thickness = action.get("thickness")
    if not _is_finite_number(thickness) or float(thickness) <= 0:
        return None, f"{prefix}: thickness must be a number greater than zero"

    empty_value = action.get("emptyValue", -1000)
    if not _is_finite_number(empty_value):
        return None, f"{prefix}: emptyValue must be a finite number"

    return {
        "type": "cut",
        "start": start,
        "end": end,
        "depthDirection": depth_direction,
        "thickness": float(thickness),
        "emptyValue": float(empty_value),
    }, None


def _validate_marker_stroke_action(action, index):
    prefix = f"Action {index + 1}"
    stroke_id = action.get("strokeId")
    color = action.get("color")
    if not isinstance(stroke_id, str) or not stroke_id.strip():
        return None, f"{prefix}: strokeId is required"
    if not isinstance(color, str) or not color.strip():
        return None, f"{prefix}: color is required"

    points = action.get("points")
    if not isinstance(points, list):
        return None, f"{prefix}: points must be a list"
    if len(points) > MAX_STROKE_POINTS:
        return None, f"{prefix}: points exceeds limit of {MAX_STROKE_POINTS}"

    parsed_points = []
    for point_index, point in enumerate(points):
        parsed, error = _parse_vector3(point, f"{prefix}: points[{point_index}]")
        if error:
            return None, error
        parsed_points.append(parsed)

    markers = action.get("markers")
    if not isinstance(markers, list):
        return None, f"{prefix}: markers must be a list"
    if len(markers) > MAX_STROKE_POINTS:
        return None, f"{prefix}: markers exceeds limit of {MAX_STROKE_POINTS}"

    parsed_markers = []
    for marker_index, marker in enumerate(markers):
        marker_prefix = f"{prefix}: markers[{marker_index}]"
        if not isinstance(marker, dict):
            return None, f"{marker_prefix} must be an object"
        marker_id = marker.get("id")
        marker_stroke_id = marker.get("strokeId")
        marker_color = marker.get("color")
        if not isinstance(marker_id, str) or not marker_id.strip():
            return None, f"{marker_prefix}: id is required"
        if not isinstance(marker_stroke_id, str) or not marker_stroke_id.strip():
            return None, f"{marker_prefix}: strokeId is required"
        if not isinstance(marker_color, str) or not marker_color.strip():
            return None, f"{marker_prefix}: color is required"
        coordinates = _parse_coordinates(marker)
        if coordinates is None:
            return None, (
                f"{marker_prefix}: coordinates must include numeric x, y, and z values"
            )
        parsed_markers.append({
            "id": marker_id.strip(),
            "strokeId": marker_stroke_id.strip(),
            "coordinates": {
                "x": coordinates[0],
                "y": coordinates[1],
                "z": coordinates[2],
            },
            "color": marker_color.strip(),
        })

    return {
        "type": "markerStroke",
        "strokeId": stroke_id.strip(),
        "color": color.strip(),
        "points": parsed_points,
        "markers": parsed_markers,
    }, None


def _validate_label_action(action, index):
    prefix = f"Action {index + 1}"
    label_id = action.get("labelId")
    if not isinstance(label_id, str) or not label_id.strip() or len(label_id) > 200:
        return None, f"{prefix}: labelId must be a non-empty string of at most 200 characters"

    snapshots = {}
    for field in ("before", "after"):
        if field not in action:
            return None, f"{prefix}: {field} is required (object or null)"
        value = action[field]
        if value is None:
            snapshots[field] = None
            continue
        if not isinstance(value, dict) or value.get("id") != label_id:
            return None, f"{prefix}: {field}.id must match labelId"
        text = value.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            return None, f"{prefix}: {field}.text must contain 1 to 500 characters"
        position, error = _parse_vector3(value.get("position"), f"{prefix}: {field}.position")
        if error:
            return None, error
        snapshots[field] = {"id": label_id, "text": text.strip(), "position": position}

    if snapshots["before"] is None and snapshots["after"] is None:
        return None, f"{prefix}: a label action must have a before or after snapshot"
    return {"type": "label", "labelId": label_id, **snapshots}, None


def _validate_history_payload(data):
    if not isinstance(data, dict):
        return None, "Missing data"

    revision = data.get("revision")
    if type(revision) is not int or revision < 0:
        return None, "revision must be a non-negative integer"

    actions = data.get("actions")
    if not isinstance(actions, list):
        return None, "actions must be a list"
    if len(actions) > MAX_HISTORY_ACTIONS:
        return None, f"actions exceeds limit of {MAX_HISTORY_ACTIONS}"

    cursor = data.get("cursor")
    if type(cursor) is not int or cursor < 0 or cursor > len(actions):
        return None, "cursor must be an integer between 0 and len(actions)"

    parsed_actions = []
    for index, action in enumerate(actions):
        if not isinstance(action, dict):
            return None, f"Action {index + 1} must be an object"
        action_type = action.get("type")
        if action_type == "cut":
            parsed, error = _validate_cut_action(action, index)
        elif action_type == "markerStroke":
            parsed, error = _validate_marker_stroke_action(action, index)
        elif action_type == "label":
            parsed, error = _validate_label_action(action, index)
        else:
            return None, f"Action {index + 1}: type must be 'cut', 'markerStroke', or 'label'"
        if error:
            return None, error
        parsed_actions.append(parsed)

    return (revision, cursor, parsed_actions), None


@app.route("/api/scans/<scan_id>/history", methods=["GET"])
@app.route("/api/scans/<scan_id>/history/list", methods=["POST"])
@require_session
@require_scan_owner
def get_scan_history(scan_id):
    try:
        with connect() as db:
            history = db.query(ScanHistory).filter_by(scan_id=scan_id).first()
            return jsonify(_history_response(history, scan_id)), 200
    except Exception:
        app.logger.exception("Failed to get scan history")
        return jsonify({"error": "An internal error has occurred"}), 500


@app.route("/api/scans/<scan_id>/history", methods=["PUT"])
@require_session
@require_scan_owner
def put_scan_history(scan_id):
    data = request.get_json(silent=True)
    parsed, error = _validate_history_payload(data)
    if error:
        return jsonify({"error": error}), 400
    revision, cursor, actions = parsed

    try:
        with connect() as db:
            scan = db.query(Dicom).filter_by(upload_id=scan_id).first()
            if not scan:
                return jsonify({"error": "Scan not found"}), 404

            history = db.query(ScanHistory).filter_by(scan_id=scan_id).first()
            current_revision = history.revision if history is not None else 0
            if revision != current_revision:
                response = _history_response(history, scan_id)
                response["error"] = "History revision conflict"
                response["code"] = "REVISION_CONFLICT"
                return jsonify(response), 409

            if history is None:
                history = ScanHistory(
                    scan_id=scan_id,
                    revision=1,
                    cursor=cursor,
                    actions=actions,
                )
                db.add(history)
            else:
                history.revision = current_revision + 1
                history.cursor = cursor
                history.actions = actions

            db.flush()
            return jsonify(_history_response(history, scan_id)), 200
    except Exception:
        app.logger.exception("Failed to save scan history")
        return jsonify({"error": "An internal error has occurred"}), 500


@app.route("/api/render_dicom/<upload_id>", methods=["GET", "POST"])
@require_session
@require_scan_owner
def render_dicom(upload_id):
    # 1. Sanitize the user input
    safe_upload_id = secure_filename(upload_id)
    if not safe_upload_id:
        return jsonify({"error": "Invalid upload ID"}), 400

    with connect() as db:
        file_records = (
            db.query(DicomFile)
            .filter_by(upload_id=safe_upload_id)
            .order_by(DicomFile.filename.asc())
            .all()
        )
    if not file_records:
        return jsonify({"error": "Upload ID not found"}), 404

    temp_dir = materialize_dicom_files(file_records)
    dicom_dir = temp_dir.name
    try:
        volume, spacing = load_dicom_series_as_numpy(dicom_dir)
    except Exception as e:
        temp_dir.cleanup()
        print("Failed to read DICOM series:", e)
        return jsonify({"error": f"Failed to read DICOM series: {e}"}), 500
    
    image_data = numpy_volume_to_vtk_image(volume, spacing)
    
    output_filename = "volume.vti"
    output_path = os.path.join(dicom_dir, output_filename)
    
    writer = vtk.vtkXMLImageDataWriter()
    writer.SetFileName(output_path)
    writer.SetInputData(image_data)
    writer.Write()

    try:
        with open(output_path, "rb") as rendered_file:
            rendered_data = rendered_file.read()
    finally:
        temp_dir.cleanup()
    return send_file(BytesIO(rendered_data), mimetype="application/octet-stream")

@app.route("/api/render_dicom/<upload_id>/metadata", methods=["GET", "POST"])
@require_session
@require_scan_owner
def render_dicom_metadata(upload_id):
    """Extract physical dimensions and metadata from the DICOM series."""

    safe_upload_id = secure_filename(upload_id)
    if not safe_upload_id:
        return jsonify({"error": "Invalid upload ID"}), 400
    
    with connect() as db:
        file_records = (
            db.query(DicomFile)
            .filter_by(upload_id=safe_upload_id)
            .order_by(DicomFile.filename.asc())
            .all()
        )
    if not file_records:
        return jsonify({"error": "Upload ID not found"}), 404

    temp_dir = materialize_dicom_files(file_records)
    dicom_dir = temp_dir.name
    dicom_files = [record.filename for record in file_records]

    if not dicom_files:
        temp_dir.cleanup()
        return jsonify({"error": "No DICOM files found"}), 404
    
    try:
        first_dicom = os.path.join(dicom_dir, dicom_files[0])
        ds = pydicom.dcmread(first_dicom)

        rows = int(ds.Rows) if hasattr(ds, "Rows") else None
        columns = int(ds.Columns) if hasattr(ds, "Columns") else None

        # Convert pydicom MultiValue/DS values to native JSON-compatible numbers.
        pixel_spacing = [
            float(value) if value is not None else None
            for value in getattr(ds, "PixelSpacing", [None, None])
        ]
        raw_slice_thickness = getattr(ds, "SliceThickness", None)
        slice_thickness = float(raw_slice_thickness) if raw_slice_thickness is not None else None
        
        spacing_between_slices = None
        if hasattr(ds, "SpacingBetweenSlices"):
            spacing_between_slices = float(ds.SpacingBetweenSlices)

         # Patient Info 
        patient_name = str(ds.PatientName) if hasattr(ds, "PatientName") else None
        patient_id = str(ds.PatientID) if hasattr(ds, "PatientID") else None
        patient_birth_date = str(ds.PatientBirthDate) if hasattr(ds, "PatientBirthDate") else None
        patient_sex = str(ds.PatientSex) if hasattr(ds, "PatientSex") else None

        # Study Info
        study_date = str(ds.StudyDate) if hasattr(ds, "StudyDate") else None
        study_time = str(ds.StudyTime) if hasattr(ds, "StudyTime") else None
        study_description = str(ds.StudyDescription) if hasattr(ds, "StudyDescription") else None

        #Series Info
        series_description = str(ds.SeriesDescription) if hasattr(ds, "SeriesDescription") else None
        series_number = str(ds.SeriesNumber) if hasattr(ds, "SeriesNumber") else None
        modality = str(ds.Modality) if hasattr(ds, "Modality") else None
        window_center = str(ds.WindowCenter) if hasattr(ds, "WindowCenter") else None
        window_width = str(ds.WindowWidth) if hasattr(ds, "WindowWidth") else None
        rescale_slope = str(ds.RescaleSlope) if hasattr(ds, "RescaleSlope") else None
        rescale_intercept = str(ds.RescaleIntercept) if hasattr(ds, "RescaleIntercept") else None

        # Volume Dimensions
        volume_depth = len(dicom_files)
        if slice_thickness:
            physical_depth = volume_depth * slice_thickness
        else:
            physical_depth = None


        # First Slice Intensity Range
        pixel_array = ds.pixel_array
        intensity_min = float(np.min(pixel_array))
        intensity_max = float(np.max(pixel_array))
        
        metadata = {
            "upload_id": upload_id,
            "physical_dimensions": {
                "rows": rows,
                "columns": columns,
                "pixel_spacing_mm": pixel_spacing,
                "slice_thickness_mm": slice_thickness,
                "spacing_between_slices_mm": spacing_between_slices,
                "number_of_slices": volume_depth,
                "physical_height_mm": rows * pixel_spacing[1] if pixel_spacing and rows and len(pixel_spacing) > 1 and pixel_spacing[1] else None,
                "physical_width_mm": columns * pixel_spacing[0] if pixel_spacing and columns and len(pixel_spacing) > 0 and pixel_spacing[0] else None,
                "physical_depth_mm": physical_depth
            },
            "patient_info": {
                "name": patient_name,
                "id": patient_id,
                "birth_date": patient_birth_date,
                "sex": patient_sex
            },
            "study_info": {
                "date": study_date,
                "time": study_time,
                "description": study_description
            },
            "series_info": {
                "description": series_description,
                "number": series_number,
                "modality": modality,
                "total_files": len(dicom_files)
            },
            "image_processing": {
                "window_center": window_center,
                "window_width": window_width,
                "rescale_slope": rescale_slope,
                "rescale_intercept": rescale_intercept,
                "intensity_range": {
                    "min": intensity_min,
                    "max": intensity_max
                }
            }
        }
        
        return jsonify({"status": "success", "data": metadata}), 200
        
    except Exception as e:
        print("Error extracting DICOM metadata:", e)
        return jsonify({"error": f"Failed to extract metadata: {str(e)}"}), 500
    finally:
        temp_dir.cleanup()



@app.route("/api/download_dicom/<upload_id>", methods=["GET", "POST"])
@require_session
@require_scan_owner
def download_dicom(upload_id):
    safe_upload_id = secure_filename(upload_id)
    if not safe_upload_id:
        return jsonify({"error": "Invalid upload ID"}), 400

    with connect() as db:
        file_records = (
            db.query(DicomFile)
            .filter_by(upload_id=safe_upload_id)
            .order_by(DicomFile.filename.asc())
            .all()
        )
    if not file_records:
        return jsonify({"error": "Upload ID not found"}), 404

    temp_dir = materialize_dicom_files(file_records)
    dicom_dir = temp_dir.name
    try:
        zip_filename = f"{safe_upload_id}.zip"
        zip_path = os.path.join(temp_dir.name, zip_filename)
        with zipfile.ZipFile(zip_path, 'w') as zipf:
            for root, _, files in os.walk(dicom_dir):
                for file in files:
                    if file == zip_filename:
                        continue
                    file_path = os.path.join(root, file)
                    arcname = os.path.relpath(file_path, dicom_dir)
                    zipf.write(file_path, arcname)

        with open(zip_path, "rb") as archive:
            archive_data = archive.read()
        temp_dir.cleanup()
        return send_file(
            BytesIO(archive_data), mimetype="application/zip", as_attachment=True,
            download_name=zip_filename
        )
    
    except Exception as e:
        temp_dir.cleanup()
        print("Failed to create ZIP archive:", e)
        return jsonify({"error": f"Failed to create ZIP archive: {e}"}), 500

# for list of active upload sessions
@app.route("/api/sessions", methods=["GET", "POST"])
@require_session
def list_sessions():
    try:
        with connect() as db:
            sessions = [
                upload_id for (upload_id,) in (
                    db.query(DicomFile.upload_id)
                    .join(Dicom, Dicom.upload_id == DicomFile.upload_id)
                    .filter(Dicom.user_id == g.user_id)
                    .distinct()
                    .all()
                )
            ]
        
        return jsonify({"sessions": sessions}), 200
    
    except Exception as e:
        app.logger.exception("Failed to list sessions")
        return jsonify({"error": "Failed to list sessions"}), 500

@app.route("/api/health", methods=["GET"])
def health_check():
    return jsonify({"message": "Surgery Simulator API is running"}), 200

@app.errorhandler(404)
def not_found(error):
    return jsonify({"error": "Resource not found"}), 404

@app.errorhandler(500)
def internal_error(error):
    return jsonify({"error": "Internal server error"}), 500

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
