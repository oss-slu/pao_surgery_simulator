from typing import List
from sqlalchemy import ForeignKey
from sqlalchemy import CheckConstraint
from sqlalchemy import String
from sqlalchemy import Boolean
from sqlalchemy import Float
from sqlalchemy import Integer
from sqlalchemy import JSON
from sqlalchemy import LargeBinary
from sqlalchemy import TIMESTAMP
from sqlalchemy import func
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from base import Base
from datetime import datetime

class LoginSession(Base):
    """Server-side record; possession of a token alone does not establish validity."""
    __tablename__ = "login_sessions"
    __table_args__ = (
        CheckConstraint("expires_at > issued_at", name="login_session_valid_lifetime"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(43), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    issued_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, index=True
    )
    revoked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
class User(Base):
    __tablename__ = "users"
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_name: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    user_email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    user_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    user_organization: Mapped[str] = mapped_column(String(255), nullable=True)
    user_password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True)
    patients: Mapped[List["Patient"]] = relationship("Patient", back_populates="user", cascade="all, delete-orphan")
    images: Mapped[List["Image"]] = relationship("Image", back_populates="user", cascade="all, delete-orphan")
    dicom_uploads: Mapped[List["Dicom"]] = relationship("Dicom", back_populates="user", cascade="all, delete-orphan")
    patient_scans: Mapped[List["Patient_Scan"]] = relationship("Patient_Scan", back_populates="user", cascade="all, delete-orphan")

class Patient(Base):
    __tablename__ = "patients"
    patient_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    patient_name: Mapped[str] = mapped_column(String(255), nullable=False)
    patient_age: Mapped[int] = mapped_column(Integer, nullable=False)
    date: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    user: Mapped["User"] = relationship("User", back_populates="patients")
    images: Mapped[List["Image"]] = relationship("Image", back_populates="patient", cascade="all, delete-orphan")

class Image(Base):
    __tablename__ = "images"
    image_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.patient_id"), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(255), nullable=False)
    upload_date: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    user: Mapped["User"] = relationship("User", back_populates="images")
    patient: Mapped["Patient"] = relationship("Patient", back_populates="images")

class Dicom(Base):
    __tablename__ = "dicom_uploads"
    upload_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    patient_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    upload_date: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    user: Mapped["User"] = relationship("User", back_populates="dicom_uploads")
    files: Mapped[List["DicomFile"]] = relationship(
        "DicomFile", back_populates="upload", cascade="all, delete-orphan"
    )
    labels: Mapped[List["Label"]] = relationship("Label", back_populates="scan", cascade="all, delete-orphan")
    history: Mapped["ScanHistory | None"] = relationship(
        "ScanHistory", back_populates="scan", cascade="all, delete-orphan", uselist=False
    )

class DicomFile(Base):
    """A DICOM slice stored in PostgreSQL instead of the service filesystem."""
    __tablename__ = "dicom_files"
    upload_id: Mapped[str] = mapped_column(
        ForeignKey("dicom_uploads.upload_id", ondelete="CASCADE"), primary_key=True
    )
    filename: Mapped[str] = mapped_column(String(255), primary_key=True)
    file_data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    upload: Mapped["Dicom"] = relationship("Dicom", back_populates="files")

class Label(Base):
    __tablename__ = "labels"
    label_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    x: Mapped[float] = mapped_column(Float, nullable=False)
    y: Mapped[float] = mapped_column(Float, nullable=False)
    z: Mapped[float] = mapped_column(Float, nullable=False)
    body_part_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scan_2d_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scan_3d_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scan_id: Mapped[str] = mapped_column(ForeignKey("dicom_uploads.upload_id"), nullable=False, index=True)
    visible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    scan: Mapped["Dicom"] = relationship("Dicom", back_populates="labels")

class ScanHistory(Base):
    __tablename__ = "scan_histories"
    __table_args__ = (
        CheckConstraint("revision >= 0", name="scan_history_revision_nonnegative"),
        CheckConstraint("cursor >= 0", name="scan_history_cursor_nonnegative"),
    )

    scan_id: Mapped[str] = mapped_column(
        ForeignKey("dicom_uploads.upload_id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cursor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, server_default=func.now(), onupdate=func.now()
    )
    scan: Mapped["Dicom"] = relationship("Dicom", back_populates="history")

class Patient_Scan(Base):
    __tablename__ = "patient_scans"
    scan_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    scan_name: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    user: Mapped["User"] = relationship("User", back_populates="patient_scans")
