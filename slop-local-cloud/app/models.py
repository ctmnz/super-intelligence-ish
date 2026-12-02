from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PortMapping(BaseModel):
    protocol: Literal["tcp", "udp"] = "tcp"
    guest_port: int = Field(..., ge=1, le=65535)
    host_port: int | None = Field(default=None, ge=1024, le=65535)
    description: str = ""


class SecurityGroupRuleCreate(BaseModel):
    protocol: Literal["tcp", "udp"] = "tcp"
    guest_port: int = Field(..., ge=1, le=65535)
    host_port: int | None = Field(default=None, ge=1024, le=65535)
    description: str = ""


class SecurityGroupRuleOut(SecurityGroupRuleCreate):
    id: int


class SecurityGroupCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: str = ""
    rules: list[SecurityGroupRuleCreate] = Field(default_factory=list)


class SecurityGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = None
    rules: list[SecurityGroupRuleCreate] | None = None


class SecurityGroupOut(BaseModel):
    id: str
    name: str
    description: str
    rules: list[SecurityGroupRuleOut]
    created_at: str


class KeyPairCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)


class KeyPairImport(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    public_key: str = Field(..., min_length=16)


class KeyPairOut(BaseModel):
    id: str
    name: str
    public_key: str
    fingerprint: str
    created_at: str


class KeyPairCreatedOut(KeyPairOut):
    private_key: str


class ImageRegisterLocal(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    local_path: str = Field(..., min_length=1)
    description: str = ""
    os_type: str = "linux"
    default_user: str = "ubuntu"
    format: Literal["qcow2", "raw", "iso"] = "qcow2"


class ImageRegisterURL(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    source_url: str = Field(..., min_length=8)
    description: str = ""
    os_type: str = "linux"
    default_user: str = "ubuntu"
    format: Literal["qcow2", "raw", "iso"] = "qcow2"


class ImageOut(BaseModel):
    id: str
    name: str
    description: str
    os_type: str
    default_user: str
    source_url: str | None = None
    local_path: str | None = None
    format: str
    size_bytes: int
    status: str
    download_progress: int
    error_message: str | None = None
    is_builtin: bool
    created_at: str


class InstanceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    image_id: str
    instance_type: str = "t3.micro"
    vcpus: int | None = Field(default=None, ge=1, le=64)
    memory_mb: int | None = Field(default=None, ge=128, le=131072)
    disk_gb: int | None = Field(default=None, ge=1, le=2000)
    key_pair_id: str | None = None
    security_group_id: str | None = "sg-default"
    network_mode: Literal["auto", "bridge", "user"] = "auto"
    bridge_name: str | None = None
    static_ip: str | None = None
    extra_ports: list[PortMapping] = Field(default_factory=list)
    user_data: str = ""
    default_password: str = ""
    tags: dict[str, str] = Field(default_factory=dict)
    auto_start: bool = True


class InstanceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    instance_type: str | None = None
    vcpus: int | None = Field(default=None, ge=1, le=64)
    memory_mb: int | None = Field(default=None, ge=128, le=131072)
    disk_gb: int | None = Field(default=None, ge=1, le=2000)
    security_group_id: str | None = None
    network_mode: Literal["bridge", "user"] | None = None
    bridge_name: str | None = None
    static_ip: str | None = None
    port_mappings: list[PortMapping] | None = None
    user_data: str | None = None
    default_password: str | None = None
    tags: dict[str, str] | None = None


class InstanceOut(BaseModel):
    id: str
    name: str
    state: str
    image_id: str
    image_name: str | None = None
    default_user: str | None = None
    instance_type: str
    vcpus: int
    memory_mb: int
    disk_gb: int
    key_pair_id: str | None = None
    key_pair_name: str | None = None
    security_group_id: str | None = None
    security_group_name: str | None = None
    network_mode: str = "bridge"
    bridge_name: str | None = None
    mac_address: str | None = None
    private_ip: str | None = None
    static_ip: str | None = None
    user_data: str
    has_password: bool = False
    tags: dict[str, str]
    port_mappings: list[PortMapping]
    ssh_command: str | None = None
    pid: int | None = None
    error_message: str | None = None
    created_at: str
    updated_at: str
    launched_at: str | None = None
