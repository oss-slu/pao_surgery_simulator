# Architecture Diagram

These diagrams describe the checked-in application structure and runtime data paths. They focus on the scan upload and viewing workflow, its persistence boundaries, and the API components that protect user-owned scans.

## Application Architecture

<!-- mermaid-checked: no \n, no em-dash/en-dash, no {} in labels, subgraphs are id["label"], arrows use quoted labels, all subgraphs closed by end, ids unique -->
```mermaid
flowchart TD
    subgraph Client["Client"]
        Browser["Web browser"]
    end
    subgraph Frontend["Frontend - React"]
        AppUI["React app and routes"]
        AccountUI["Login and signup UI"]
        VerifyUI["Email verification page"]
        DashboardUI["Scan dashboard"]
        ViewerUI["VTK.js viewer and edit tools"]
        Transport["Session API transport"]
    end
    subgraph Backend["Backend - Flask"]
        AccountAPI["Account and session API"]
        ScanAPI["Scan and label API"]
        HistoryAPI["Scan edit history API"]
        Guard["Session and ownership checks"]
        Processing["DICOM to VTI processing"]
        Mailer["Verification mail helper"]
    end
    subgraph Persistence["Persistence"]
        Database[("PostgreSQL")]
        Uploads[("DICOM and VTI files")]
    end
    subgraph Email["Email delivery"]
        Delivery["Console or configured SMTP"]
    end
    subgraph Identity["External identity"]
        Google["Google Identity Services"]
    end

    Browser -->|"loads"| AppUI
    Browser -->|"loads sign in script"| Google
    AppUI -->|"routes to"| AccountUI
    AppUI -->|"routes to"| VerifyUI
    AppUI -->|"routes to"| DashboardUI
    AppUI -->|"routes to"| ViewerUI
    AccountUI -->|"account and resend requests"| AccountAPI
    Google -->|"returns ID token"| AccountUI
    AccountUI -->|"credential exchange"| AccountAPI
    VerifyUI -->|"verification request"| AccountAPI
    DashboardUI -->|"scan requests"| Transport
    ViewerUI -->|"volume and label requests"| Transport
    Transport -->|"scan calls"| ScanAPI
    Transport -->|"history calls"| HistoryAPI
    ScanAPI -->|"protected operations"| Guard
    HistoryAPI -->|"protected operations"| Guard
    Guard -->|"validates session and owner"| Database
    AccountAPI -->|"users and login sessions"| Database
    AccountAPI -->|"verifies ID token"| Google
    AccountAPI -->|"signup and resend verification"| Mailer
    Mailer -->|"sends verification message"| Delivery
    ScanAPI -->|"scan metadata and labels"| Database
    HistoryAPI -->|"revisioned edit actions"| Database
    ScanAPI -->|"requests conversion"| Processing
    Processing -->|"reads source series"| Uploads
    Processing -->|"writes generated volume"| Uploads
    Processing -->|"returns VTI data"| ScanAPI
    ScanAPI -->|"serves volume or archive"| Transport
    ScanAPI -->|"stores uploaded DICOM series"| Uploads
```

### Technology Stack Summary

| Layer | Technology | Version | Purpose |
|---|---|---|---|
| Browser UI | React | 18.2.0 | Account, scan, and verification workflows |
| 3D visualization and editing | VTK.js | 36.12.0 | Renders VTI volumes and supports edit tools |
| Frontend runtime | Node.js | 18 in Docker | Runs the React development server |
| API | Flask | 3.1.3 | Account, scan, label, history, and rendering endpoints |
| Google authentication | GIS and google-auth | GIS browser SDK; 2.40.3 | Browser ID token and server-side verification |
| Image processing | pydicom, VTK, NumPy | 2.4.5, 9.6.2, 2.5.2 | Reads DICOM series and creates VTI volumes |
| Data access | SQLAlchemy | 2.0.52 | Maps and queries application records |
| Relational database | PostgreSQL | 14 in Compose | Stores users, sessions, scans, labels, and edit history |
| Container orchestration | Docker Compose | 3.8 file format | Starts frontend, backend, and database services |

### Data Storage & External Services

PostgreSQL stores users, login sessions, DICOM-upload metadata, uploaded marker records, and scan edit-history JSON. Source DICOM files and generated `volume.vti` files are stored under `backend/uploads`; Compose bind-mounts this directory but does not define a persistent database volume. The viewer persists cuts, model-label changes, and marker strokes in revisioned scan history; marker records are separately uploaded through the label API. Google Identity Services provides sign-in credentials that the backend verifies with `google-auth`. Signup and resend-verification use a mail helper; console output is the default, while SMTP is configurable.

### Key Architectural Decisions

- A single Flask API serves account/session operations, scan metadata, labels, file downloads, and volume conversion to the React client.
- Scan metadata is relational, while medical-image data and generated VTI volumes are filesystem assets. Backups and deployments must account for both.
- Protected scan operations validate a database-backed session and verify scan ownership before accessing files or labels.
- Accounts must verify their email before login; signup and resend requests deliver verification messages through console or configured SMTP.
- Google sign-in exchanges verified provider ID tokens for the same application session used by password login; accounts are not automatically linked by email.
- Viewer edits are stored as per-scan JSON action history with revision checks, separate from source DICOM files.

## Component Relationships

<!-- mermaid-checked: no \n, no em-dash/en-dash, no {} in labels, subgraphs are id["label"], arrows use quoted labels, all subgraphs closed by end, ids unique -->
```mermaid
flowchart LR
    subgraph cFrontend["Frontend"]
        cApp["App routes"]
        cLogin["Login and signup UI"]
        cVerify["Email verification page"]
        cDashboard["Dashboard and upload"]
        cViewer["Viewer and VTK tools"]
        cGoogleButton["Google sign in button"]
        cTransport["sessionApi"]
        cHistoryClient["historyApi"]
    end
    subgraph cApi["Flask API"]
        cAccount["Account and session handlers"]
        cScans["Scan and label handlers"]
        cHistory["Scan history handlers"]
        cDicom["DICOM conversion"]
        cGoogleVerify["Google ID token verification"]
        cMailer["Verification mail helper"]
    end
    subgraph cGuards["Cross-cutting checks"]
        cSession["Session validation"]
        cOwner["Scan ownership check"]
    end
    subgraph cPersistence["Data access"]
        cDb["SQLAlchemy models and sessions"]
        cPostgres[("PostgreSQL")]
        cFiles[("Upload filesystem")]
        cHistoryData["Scan history JSON"]
        cLabelData["Marker label records"]
    end
    subgraph cEmail["Email delivery"]
        cDelivery["Console or configured SMTP"]
    end

    cApp -->|"selects route"| cLogin
    cApp -->|"selects route"| cVerify
    cApp -->|"selects route"| cDashboard
    cApp -->|"selects route"| cViewer
    cLogin -->|"login signup and resend calls"| cAccount
    cLogin -->|"Google sign in"| cGoogleButton
    cGoogleButton -->|"ID token exchange"| cAccount
    cVerify -->|"verification call"| cAccount
    cDashboard -->|"scan calls"| cTransport
    cViewer -->|"scan and marker calls"| cTransport
    cViewer -->|"edit changes"| cHistoryClient
    cTransport -->|"scan operations"| cScans
    cHistoryClient -->|"load save and retry"| cHistory
    cAccount -->|"creates or checks records"| cDb
    cAccount -->|"sends verification message"| cMailer
    cMailer -->|"console output or SMTP"| cDelivery
    cAccount -->|"verifies ID token"| cGoogleVerify
    cGoogleVerify -->|"verified identity"| cAccount
    cScans -->|"requires authentication"| cSession
    cSession -->|"checks token record"| cDb
    cSession -.->|"guards"| cAccount
    cScans -->|"requires ownership"| cOwner
    cOwner -->|"checks scan owner"| cDb
    cOwner -.->|"guards"| cScans
    cScans -->|"reads and writes metadata"| cDb
    cDb -->|"SQL queries"| cPostgres
    cHistory -->|"reads and writes revisions"| cDb
    cHistory -->|"stores validated actions"| cHistoryData
    cScans -->|"stores uploaded markers"| cLabelData
    cLabelData -->|"relational records"| cPostgres
    cScans -->|"requests volume conversion"| cDicom
    cDicom -->|"reads DICOM and writes VTI"| cFiles
    cScans -->|"stores uploads and serves files"| cFiles
```

### Component Inventory

| Component | Layer | Type | Responsibility |
|---|---|---|---|
| `App.js` | Frontend | Router | Declares landing, login, verify, dashboard, and viewer routes; protects dashboard and viewer |
| `Login.js`, `LoginPage.js` | Frontend | Page and component | Provides login and signup UI; signup is toggled within `/login` |
| `SignUpPage.js` | Frontend | Component | Creates an account and reports verification-email status |
| `VerifyEmail.js` | Frontend | Page | Submits the email token from the `/verify` link |
| `Dashboard.js`, `UploadSection.js` | Frontend | Page and component | Lists scans, uploads DICOM files, and opens or downloads scans |
| `Viewer.js`, `VTKViewer.js`, `ModelLabels.js` | Frontend | Page, visualization, and interaction | Displays the volume and provides labels, markers, cuts, and undo/redo |
| `historyApi.js`, `editHistory.js` | Frontend | API and state helpers | Loads/saves scan edit history and manages undo/redo actions |
| `sessionApi.js` | Frontend | Transport helper | Stores session state, renews sessions, and sends authenticated requests |
| `GoogleContinueButton.js`, `googleAuth.js` | Frontend | Identity integration | Loads Google Identity Services and exchanges ID tokens for app sessions |
| `app.py` account routes | API | Flask route handlers | Signup, password/Google login, email verification/resend, logout, and session renewal |
| `google_auth.py` | Backend | Identity verifier | Verifies Google ID tokens and resolves provider identity |
| `app.py` scan routes | API | Flask route handlers | Uploads, lists, renames, downloads, renders, labels, and marker records |
| `app.py` history routes | API | Flask route handlers | Validates and persists per-scan edit history with revision checks |
| `ScanHistory` | Data access | SQLAlchemy model | Stores revisioned action history for one scan |
| `require_session` | Cross-cutting | Decorator | Validates the submitted login session for protected operations |
| `require_scan_owner` | Cross-cutting | Decorator | Confirms the authenticated user owns the requested scan |
| `session_tokens.py` | Backend | Session service | Creates, validates, renews, and revokes database-backed sessions |
| `db.py`, `models.py` | Data access | SQLAlchemy | Manages database connections and maps users, scans, labels, and edit history |
| DICOM processing in `app.py` | Backend | Processing component | Reads DICOM series, constructs a volume, and writes VTI output |
| `backend/uploads` | Persistence | Filesystem storage | Holds uploaded DICOM files, generated VTI files, and download inputs |
| `mailer.py` | Backend | Mail service helper | Sends verification messages to console by default or through configured SMTP |
