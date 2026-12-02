import React, { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import toast from "react-hot-toast";
import Sidebar from "../components/Sidebar";
import WelcomeSection from "../components/WelcomeSection";
import UploadSection from "../components/UploadSection";
import { sessionFetch, logoutSession } from "../sessionApi";

const API_BASE = process.env.REACT_APP_API_BASE || "http://127.0.0.1:5000";

/**
 * Dashboard page (route: /dashboard)
 *
 * Wraps the existing Sidebar, WelcomeSection, and UploadSection components.
 * Reads the logged-in username from localStorage (set by Login page).
  * On logout, revokes the backend session, clears cookies/account data, and returns to login.
 * 
 * Loads saved uploads on mount and adds successful new uploads to the list in memory.
 */
function Dashboard() {
    const navigate = useNavigate();
    const [showUpload, setShowUpload] = useState(false);
    const [username, setUsername] = useState("User"); /* Changed to fix the white screen issue */
    const [scans, setScans] = useState([]);
    const [searchQuery, setSearchQuery] = useState("");
    const [loadingScans, setLoadingScans] = useState(true);
    const [scansError, setScansError] = useState("");

    useEffect(() => {
        const userId = localStorage.getItem("user_id");
        if (!userId) {
            setScansError("Please log in to view your saved scans.");
            setLoadingScans(false);
            return;
        }

        const controller = new AbortController();
        const loadScans = async () => {
            setLoadingScans(true);
            setScansError("");
            try {
                const response = await sessionFetch(
                    `${API_BASE}/api/users/${encodeURIComponent(userId)}/scans`,
                    { method: "POST", body: {}, signal: controller.signal }
                );
                if (!response.ok) {
                    throw new Error(`Unable to load saved scans (HTTP ${response.status}).`);
                }
                const uploads = await response.json();
                if (!Array.isArray(uploads)) {
                    throw new Error("The server returned an invalid scan list.");
                }
                const savedScans = uploads.map((upload) => ({
                    id: upload.upload_id,
                    addedAt: upload.upload_date,
                    patientName: upload.patient_name || "patient_name",
                    files: upload.files,
                }));
                if (controller.signal.aborted) return;
                // Preserve uploads completed while the initial request was pending.
                setScans((previous) => [
                    ...previous,
                    ...savedScans.filter((scan) => !previous.some((item) => item.id === scan.id)),
                ]);
            } catch (error) {
                if (!controller.signal.aborted) {
                    setScansError(error.message || "Unable to load saved scans.");
                }
            } finally {
                if (!controller.signal.aborted) setLoadingScans(false);
            }
        };

        loadScans();
        return () => controller.abort();
    }, []);
    const handleUploadComplete = (fileNames, upload = {}) => {
        const addedAt = upload.addedAt || new Date().toISOString();
        const patientName = typeof upload.patientName === "string"
            ? upload.patientName.trim() : "";
        if (upload.uploadId) {
            setScans((previous) => [
                {
                    id: upload.uploadId,
                    patientName: patientName || "patient_name",
                    addedAt,
                    files: [...fileNames],
                },
                ...previous,
            ]);
            navigate(`/viewer/${encodeURIComponent(upload.uploadId)}`);
        }
    };

    const handleOpenScan = (scanId) => {
        toast.success("Previous upload reopened successfully");
        navigate(`/viewer/${encodeURIComponent(scanId)}`);
    };
    
    const handlePatientRename = async (scanId, value) => {
        const response = await sessionFetch(
            `${API_BASE}/api/scans/${encodeURIComponent(scanId)}`,
            { method: "PATCH", body: { patient_name: value } }
        );
        const data = await response.json();
        if (!response.ok) {
            throw new Error(data.error || "Unable to save patient name.");
        }
        setScans((previous) => previous.map((scan) =>
            scan.id === scanId ? { ...scan, patientName: data.patient_name } : scan
        ));
    };
    
    useEffect(() => {
        const stored = localStorage.getItem("user_name");
        if (stored) setUsername(stored);
    }, []);


    const handleLogout = async () => {
        try {
            await logoutSession(API_BASE);
            toast.success("Logged out successfully");
            navigate("/login", { replace: true });
        } catch (error) {
            toast.error(error.message || "Unable to log out. Please try again.");
        }
    };

    /* Removed to fix the white screen issue */
    //if (!username) return null; // still resolving auth

    const normalizedQuery = searchQuery.trim().toLowerCase();
    const filteredScans = normalizedQuery
        ? scans.filter((scan) =>
            (scan.patientName || "").toLowerCase().includes(normalizedQuery) ||
            String(scan.id || "").toLowerCase().includes(normalizedQuery)
        )
        : scans;

    return (
        <div className="app-shell">
            <Sidebar
                username={username}
                onHome={() => navigate("/")}
                onLogout={handleLogout}
            />
            <main className="main-content">
                <div className="page-container">
                    {showUpload ? (
                        <UploadSection
                            apiBase={API_BASE}
                            onUploadComplete={handleUploadComplete}
                            onBack={() => setShowUpload(false)}
                        />
                    ) : (
                        <WelcomeSection
                            username={username}
                            onUploadClick={() => setShowUpload(true)}
                        />
                    )}
                    {!showUpload && <section
                        className="welcome-card"
                        aria-labelledby="patient-scans-heading"
                        style={{ marginTop: "1.5rem" }}
                    >
                        <h2 id="patient-scans-heading" style={{ marginTop: 0 }}>
                            Saved Scans
                        </h2>
                        <p className="welcome-text" id="patient-scans-description">
                            This table lists all the scans you have previously uploaded. Click on a patient's name to edit it if needed.
                        </p>
                        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", marginBottom: "0.75rem", flexWrap: "wrap" }}>
                            <input
                                type="search"
                                aria-label="Search patients"
                                placeholder="Search by patient name or upload ID..."
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                                style={{
                                    flex: "1 1 240px",
                                    maxWidth: "360px",
                                    padding: "0.5rem 0.75rem",
                                    borderRadius: "6px",
                                    border: "1px solid #d1d5db",
                                    fontSize: "0.95rem",
                                }}
                            />
                            {searchQuery && (
                                <button
                                    type="button"
                                    className="primary-btn"
                                    aria-label="Clear search"
                                    onClick={() => setSearchQuery("")}
                                >
                                    Clear
                                </button>
                            )}
                        </div>
                        {loadingScans ? (
                            <p role="status">Loading saved scans...</p>
                        ) : scansError ? (
                            <p role="alert">{scansError}</p>
                        ) : (
                            <p role="status"><strong>
                                {scans.length === 0
                                    ? "No patient scans found. Click 'New Patient Scan' to begin."
                                    : normalizedQuery && filteredScans.length === 0
                                        ? "No matching patients found."
                                        : normalizedQuery
                                            ? `${filteredScans.length} of ${scans.length} scans`
                                            : `${scans.length} scans`}
                            </strong></p>
                        )}
                        <div style={{ overflowX: "auto" }}>
                            <table
                                aria-labelledby="patient-scans-heading"
                                aria-describedby="patient-scans-description"
                                style={{ width: "100%", borderCollapse: "collapse", textAlign: "left" }}
                            >
                                <thead style={{ background: "#f4f6fb", color: "#1f2937" }}>
                                    <tr>
                                        <th scope="col" style={cellStyle}>Upload ID</th>
                                        <th scope="col" style={cellStyle}>Date Added</th>
                                        <th scope="col" style={cellStyle}>Patient Name</th>
                                        <th scope="col" style={cellStyle}>Actions</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {normalizedQuery && filteredScans.length === 0 ? (
                                        <tr>
                                            <td colSpan={4} style={{ ...cellStyle, textAlign: "center", color: "#6b7280" }}>
                                                No matching patients found.
                                            </td>
                                        </tr>
                                    ) : (
                                        filteredScans.map((scan) => (
                                        <tr key={scan.id}>
                                            <th scope="row" style={cellStyle}>
                                                <span style={{ overflowWrap: "anywhere" }}>{scan.id}</span>
                                                <details style={{ marginTop: "0.5rem", fontWeight: 400 }}>
                                                    <summary style={{ cursor: "pointer" }}>DICOM files</summary>
                                                    <div style={{ maxHeight: "10rem", overflowY: "auto", overflowWrap: "anywhere" }}>
                                                    {scan.files.join(", ")}
                                                </div>
                                                </details>
                                            </th>
                                            <td style={cellStyle}>
                                                {scan.addedAt ? (
                                                <time dateTime={scan.addedAt}>
                                                    {new Date(scan.addedAt).toLocaleString()}
                                                </time>
                                                ) : "Date unavailable"}
                                            </td>
                                            <td style={cellStyle}>
                                                <EditableScanName
                                                    value={scan.patientName}
                                                    label={`Patient name for ${scan.id}`}
                                                    onSave={(value) => handlePatientRename(scan.id, value)}
                                                />
                                            </td>
                                            <td style={cellStyle}>
                                                <button
                                                    type="button"
                                                    className="primary-btn"
                                                    aria-label={`Open scan ${scan.id}`}
                                                    onClick={() => handleOpenScan(scan.id)}
                                                >
                                                    Open scan
                                                </button>
                                            </td>
                                        </tr>
                                        ))
                                    )}
                                </tbody>
                            </table>
                        </div>
                    </section>}
                </div>
            </main>
        </div>
    );
}

function EditableScanName({ value, label, onSave }) {
    const [draft, setDraft] = useState(null);
    const [isSaving, setIsSaving] = useState(false);
    const cancelled = useRef(false);
    const saving = useRef(false);

    const saveDraft = async () => {
        if (cancelled.current || saving.current) return;
        const name = draft.trim();
        setDraft(null);
        if (!name || name === value) return;

        saving.current = true;
        setIsSaving(true);
        try {
            await onSave(name);
        } catch (error) {
            toast.error(error.message || "Unable to save patient name.");
        } finally {
            saving.current = false;
            setIsSaving(false);
        }
    };

    if (draft !== null) {
        return (
            <input
                aria-label={label}
                autoFocus
                value={draft}
                maxLength={255}
                onFocus={(event) => event.target.select()}
                onChange={(event) => setDraft(event.target.value)}
                onBlur={saveDraft}
                onKeyDown={(event) => {
                    if (event.key === "Enter") {
                        event.preventDefault();
                        event.currentTarget.blur();
                    } else if (event.key === "Escape") {
                        event.preventDefault();
                        cancelled.current = true;
                        setDraft(null);
                    }
                }}
                style={{ font: "inherit", width: "100%", minWidth: "8rem", boxSizing: "border-box" }}
            />
        );
    }

    return (
        <button
            type="button"
            aria-label={`Edit ${label.toLowerCase()}`}
            aria-busy={isSaving}
            disabled={isSaving}
            onClick={() => {
                cancelled.current = false;
                setDraft(value);
            }}
            style={{
                border: 0, padding: 0, background: "none", color: "#2563eb",
                cursor: "pointer", font: "inherit", textAlign: "left",
                textDecoration: "underline", overflowWrap: "anywhere",
            }}
        >
            {value}
        </button>
    );
}

const cellStyle = {
    padding: "0.9rem 1rem",
    borderBottom: "1px solid #e5e7eb",
    verticalAlign: "top",
};

export default Dashboard;
