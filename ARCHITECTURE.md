# Architecture Document: PAO Surgery Simulator

## Overview

PAO Surgery Simulator is a browser-based medical imaging application. Its current workflows support account creation with email verification, optional Google sign-in, authenticated DICOM uploads, scan organization and download, DICOM-to-VTI conversion, and an interactive 3D viewer with model labels, markers, cutting, and persisted undo/redo history.

The visual summary and component view are maintained in the [architecture diagrams](.github/modernize/assessment/engines/facts/architecture-diagram.md). This document describes the implementation details behind those diagrams and calls out current limitations rather than treating planned capabilities as implemented.

## Technology Stack

| Area | Technology | Version / configuration | Role |
|---|---|---|---|
| Frontend | React, React Router | React 18.2; Router 7.x | Single-page interface and navigation |
| 3D display and editing | VTK.js | 36.12.x | Reads VTI data, renders WebGL volume, supports interaction tools |
| Frontend requests | Fetch API | Browser built-in | Account calls and shared authenticated scan transport |
| Backend API | Flask, Flask-CORS | Flask 3.1.3 | REST endpoints and cross-origin API access |
| Image handling | pydicom, VTK, NumPy | pydicom 2.4.5; VTK 9.6.2; NumPy 2.5.2 | Reads DICOM series and creates VTI volumes |
| Persistence | SQLAlchemy, PostgreSQL | SQLAlchemy 2.0.52; PostgreSQL 14 in Compose | Relational records, login sessions, and edit history |
| Google authentication | Google Identity Services, `google-auth` | Browser GIS; google-auth 2.40.3 | Obtains and verifies Google ID tokens |
| Email | `mailer.py` | Console by default; SMTP configurable | Sends account verification email |
| Containers | Docker Compose | Compose file format 3.8 | Defines frontend, backend, and database services |

The backend runtime is PostgreSQL-only: `backend/db.py` constructs a PostgreSQL engine from `backend/database.ini`. SQLite appears in isolated tests, not as a configured application runtime. The frontend's active API calls use `fetch`; Axios is listed as a dependency but is not the shared session transport.

## System Structure

The React application talks to one Flask API. The API separates requests into account/session behavior, scan operations, DICOM processing, and scan-history persistence within the same Flask process. SQLAlchemy persists users, sessions, scans, labels, and scan edit histories in PostgreSQL; uploaded DICOM series and generated VTI files live in the backend upload directory. Google Identity Services provides browser sign-in credentials that the backend verifies; optional SMTP is used for email delivery.

See the [application architecture diagram](.github/modernize/assessment/engines/facts/architecture-diagram.md#application-architecture) for the high-level request and data flow, and the [component relationships diagram](.github/modernize/assessment/engines/facts/architecture-diagram.md#component-relationships) for frontend, API, guard, and data-access interactions.

### Frontend routes and components

| Route | Component | Access | Current behavior |
|---|---|---|---|
| `/` | `Landing` | Public | Landing page |
| `/login` | `Login` | Public | Hosts login and signup as two UI states |
| `/verify` | `VerifyEmail` | Public | Submits the email-verification token from the link |
| `/dashboard` | `Dashboard` | Protected | Lists, uploads, renames, opens, and downloads scans |
| `/viewer/:uploadId` | `Viewer` | Protected | Requests scan data and displays the volume with `VTKViewer` |
| Other paths | Redirect | Public | Redirects to `/login` |

`ProtectedRoute` checks for a session token before showing protected pages. `sessionApi.js` manages browser session state, expiration and renewal, authenticated scan requests, and logout. Account display values (`user_id`, `user_name`) are also kept in local storage; the backend uses the session token, not those values, as the authentication authority. The session token and expiry are stored in browser cookies, submitted in protected request bodies or multipart metadata, and may be sent as a cookie for GET requests.

The login and signup states offer email/password and optional Google sign-in. `GoogleContinueButton` loads Google's Identity Services browser script; `googleAuth.js` exchanges its ID-token credential with the Flask API and stores the returned application session. The VTK viewer supplies navigation, cutting, marker drawing, and an in-model label editor. `editHistory.js` handles undo/redo state, while `historyApi.js` loads and saves scan-specific actions. Label edits and cuts are persisted in the edit history; marker strokes are persisted there and can also be uploaded to the existing label endpoint as marker records.

### Backend responsibilities

`backend/app.py` contains Flask route handlers, request validation, DICOM processing, and the session/scan-ownership decorators. `backend/session_tokens.py` owns database-backed session creation, validation, renewal, and revocation. `backend/db.py` creates SQLAlchemy sessions and initializes tables. `backend/models.py` defines the persisted entities. `backend/mailer.py` sends verification messages to the console by default or through configured SMTP.

### Persistence model

- **`users`** stores username, email, organization, optional password hash, optional unique `google_sub` (Google subject id), and email-verification status. Google-only accounts use a null password.
- **`login_sessions`** stores a hash of the session token, session identifier, user reference, issue/expiry timestamps, and revocation status. The token lifetime is one hour.
- **`dicom_uploads`** stores a scan UUID, owner, optional patient name, and upload timestamp.
- **`labels`** stores a scan reference, label name/description, 3D coordinates, optional anatomy/scan identifiers, and visibility.
- **`scan_histories`** stores one JSON edit-action history per scan with a cursor, revision, and update timestamp. Revisions support optimistic concurrency when saving edits.
- **`patients`, `images`, and `patient_scans`** remain in the ORM model as legacy data structures; the current scan workflow uses `dicom_uploads`.
- **Filesystem assets** are stored under `backend/uploads/<upload_id>/`, including source `.dcm` files and generated `volume.vti` files.

## Account and Session Flow

1. Signup submits account details to `POST /api/signup`. The backend validates input, hashes the password, creates an unverified user, and attempts to send a verification message. If delivery fails, the account remains created and the user can request another message.
2. Verification links open `/verify?token=...`; the frontend posts the token to `POST /api/verify_email`. Verification tokens expire after 24 hours. `POST /api/resend_verification` supports requesting another message.
3. `POST /api/login` checks the password and requires the account to be verified. Google-only accounts (null password) cannot use password login. A successful login creates a database-backed one-hour session.
4. `POST /api/auth/google` verifies a Google Identity Services ID token using `google-auth`, finds or creates the user by `google_sub`, and issues the same session response shape as password login. Email is never used alone to merge accounts; matching an existing account yields `ACCOUNT_CONFLICT`. Auto-verification applies only when Google is authoritative for the email (verified Gmail or Google Workspace); otherwise the existing email-verification workflow is used. Account linking is not implemented.
5. Protected requests submit the application session token. The frontend transport refreshes sessions near expiration and supports logout; the backend validates the session record on protected operations.

Operator setup for Google Cloud clients and env vars: [docs/google-authentication.md](docs/google-authentication.md).

Email delivery defaults to console output. SMTP delivery requires mail settings and a frontend base URL in the backend environment. Verification emails are therefore not necessarily sent to an external mail server in a local development setup.

## Scan and Visualization Flow

1. The dashboard sends DICOM files to `POST /api/upload_dicom`. The backend derives the owner from the validated session, saves accepted `.dcm` files under a new UUID directory, extracts a patient name where possible, and stores the upload record.
2. The dashboard requests `GET /api/users/<user_id>/scans` for the authenticated user's scans. Scan-specific operations use both session validation and an ownership check before reaching records or files.
3. The viewer requests `GET /api/render_dicom/<upload_id>`. The backend reads and sorts the DICOM slices, constructs a NumPy volume and VTK image, writes `volume.vti`, and returns the generated file. The current implementation performs conversion when the render endpoint is called; it does not first reuse an existing VTI as a cache.
4. `VTKViewer` parses the returned VTI data and renders it using VTK.js/WebGL. The viewer loads existing edit history and replays its actions; edits are debounced and persisted with revision checks. The DICOM metadata endpoint is available to clients.
5. Users can add/edit model labels, draw markers, and apply cuts. The undo/redo stack covers these edit actions; marker records are uploaded through the label API, while the history JSON is saved in `scan_histories`.
6. Download requests create a ZIP archive from the scan's DICOM files and return it to the client.

### Current annotation scope

The viewer now provides interactive labels and edit tools. Model labels can be created and edited in 3D space; marker strokes can be uploaded as label records; and cuts, markers, and label edits are represented in persisted edit history for undo/redo. The label API still supports creating, listing, and toggling visibility. Marker history and individual marker records are stored through separate mechanisms.

History updates are debounced by the frontend and saved with the current revision. The backend validates supported action shapes and finite coordinates, caps a history at 500 actions and each marker stroke's points/markers at 10,000, and returns `409 REVISION_CONFLICT` when the submitted revision is stale. The viewer reloads the server history on conflict and offers a retry after other save failures. Cut actions are replayed against the generated volume in the browser; the source DICOM series is not rewritten.

## API Surface

All API paths below are implemented in `backend/app.py`. Except for account and health operations, scan operations require a valid session. Endpoints that address a specific scan enforce ownership; the scan-list endpoint constrains the requested user ID to the authenticated session.

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/signup` | Create an unverified account and send verification email |
| `POST` | `/api/login` | Authenticate a verified account and create a session |
| `POST` | `/api/auth/google` | Verify a Google ID token and create or resume a session |
| `POST` | `/api/verify_email` | Verify an account using a signed token |
| `POST` | `/api/resend_verification` | Resend an account verification email |
| `POST` | `/api/logout` | Revoke the submitted session |
| `POST` | `/api/session/refresh` | Replace a valid session with a new one |
| `GET`, `POST` | `/api/users/<user_id>/scans` | List the authenticated user's scans |
| `PATCH` | `/api/scans/<scan_id>` | Rename/update scan patient information |
| `POST` | `/api/upload_dicom` | Upload a DICOM series |
| `POST`, `GET` | `/api/scans/<scan_id>/labels` | Create or list labels |
| `POST` | `/api/scans/<scan_id>/labels/list` | Compatibility route for listing labels |
| `PATCH` | `/api/scans/<scan_id>/labels/<label_id>/toggle` | Toggle label visibility |
| `GET` | `/api/scans/<scan_id>/history` | Read a scan's edit history |
| `POST` | `/api/scans/<scan_id>/history/list` | Compatibility route for reading edit history |
| `PUT` | `/api/scans/<scan_id>/history` | Save edit history using revision-based conflict detection |
| `GET`, `POST` | `/api/render_dicom/<upload_id>` | Generate and return a VTI volume |
| `GET`, `POST` | `/api/render_dicom/<upload_id>/metadata` | Read DICOM metadata |
| `GET`, `POST` | `/api/download_dicom/<upload_id>` | Download the scan's DICOM files as ZIP |
| `GET`, `POST` | `/api/sessions` | List the authenticated user's upload directories |
| `GET` | `/api/health` | Basic health response |

## Security and Error Boundaries

- Protected requests are validated against database-backed session records; expired and revoked sessions are rejected.
- Operations addressed to a specific scan verify that the authenticated user owns it before accessing its metadata, labels, history, or files. The list endpoint requires the requested user ID to match the session.
- Passwords are hashed using Werkzeug. Verification links use signed, time-limited tokens.
- Google ID tokens are verified server-side (signature, audience, issuer, expiry) and are not stored. Frontend profile fields are never treated as proof of identity.
- Google accounts are keyed by the provider's `sub` claim. The system does not automatically link accounts by matching email.
- Uploaded filenames are sanitized and restricted to `.dcm`. Scan paths are checked against the upload directory boundary.
- Flask-CORS permits frontend/backend cross-origin calls. The allowed origins are not narrowed in the current application configuration.
- The backend requires `SECRET_KEY` at startup. Keep it and database credentials in environment/deployment secrets rather than source control.
- API errors generally use JSON responses with HTTP status codes; authentication and scan-ownership failures are distinguished from server errors.

## Deployment and Operational Notes

### Current local and Compose setup

- Frontend: Node 18 container, React development server on port 3000.
- Backend: Python 3.10 container, Flask app on port 5000.
- Database: PostgreSQL 14 container on port 5432.
- Upload storage: `backend/uploads` is bind-mounted into the backend container.
- Compose does not declare a persistent volume for PostgreSQL.

The backend reads its PostgreSQL connection from `backend/database.ini`; the Compose database service has its own database/user settings. Configure these together for the intended environment. The checked-in Compose file does not set an explicit backend dependency on the database, and starting the database container does not itself guarantee readiness.

The backend also requires `SECRET_KEY` from its environment. For local Compose use, configure `backend/.env` with a non-committed secret and align the database connection settings with the Compose PostgreSQL service.

The Dockerfiles start the React development server and `python app.py`; this is a development-oriented configuration, not a production deployment recipe.

### Production considerations, not current features

For production, use a production WSGI server for Flask, serve a built frontend, restrict CORS to known frontend origins, manage secrets outside the repository, and provide durable database and medical-image storage with backup/retention policies. Object storage and managed database services are possible future deployment choices; neither is wired into the current application.

## Related Documentation

- [Visual architecture and component diagrams](.github/modernize/assessment/engines/facts/architecture-diagram.md)
- [Google authentication setup](docs/google-authentication.md)
- [Project README](README.md)
- [Backend README](backend/README.md)
