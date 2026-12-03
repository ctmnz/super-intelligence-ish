package client

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

var ErrNotFound = errors.New("resource not found")

type Client struct {
	BaseURL    string
	HTTPClient *http.Client
}

func New(baseURL string) *Client {
	return &Client{
		BaseURL: strings.TrimRight(baseURL, "/"),
		HTTPClient: &http.Client{
			Timeout: 60 * time.Second,
		},
	}
}

type apiError struct {
	Detail any `json:"detail"`
}

func (c *Client) doRequest(ctx context.Context, method, path string, body any, out any) error {
	var reqBody io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return fmt.Errorf("marshal request: %w", err)
		}
		reqBody = bytes.NewReader(b)
	}

	req, err := http.NewRequestWithContext(ctx, method, c.BaseURL+path, reqBody)
	if err != nil {
		return fmt.Errorf("create request: %w", err)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	req.Header.Set("Accept", "application/json")

	resp, err := c.HTTPClient.Do(req)
	if err != nil {
		return fmt.Errorf("request %s %s failed: %w", method, path, err)
	}
	defer resp.Body.Close()

	respBytes, err := io.ReadAll(resp.Body)
	if err != nil {
		return fmt.Errorf("read response: %w", err)
	}

	if resp.StatusCode == http.StatusNotFound {
		return ErrNotFound
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var ae apiError
		if json.Unmarshal(respBytes, &ae) == nil && ae.Detail != nil {
			return fmt.Errorf("API error (%d): %v", resp.StatusCode, ae.Detail)
		}
		return fmt.Errorf("API error (%d): %s", resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}

	if out != nil && len(respBytes) > 0 {
		if err := json.Unmarshal(respBytes, out); err != nil {
			return fmt.Errorf("decode response: %w", err)
		}
	}
	return nil
}

// ---------------- Instances ----------------

type PortMapping struct {
	Protocol    string `json:"protocol"`
	GuestPort   int64  `json:"guest_port"`
	HostPort    *int64 `json:"host_port,omitempty"`
	Description string `json:"description"`
}

type InstanceCreate struct {
	Name            string            `json:"name"`
	ImageID         string            `json:"image_id"`
	InstanceType    string            `json:"instance_type"`
	VCPUs           *int64            `json:"vcpus,omitempty"`
	MemoryMB        *int64            `json:"memory_mb,omitempty"`
	DiskGB          *int64            `json:"disk_gb,omitempty"`
	KeyPairID       *string           `json:"key_pair_id,omitempty"`
	SecurityGroupID *string           `json:"security_group_id,omitempty"`
	NetworkMode     string            `json:"network_mode"`
	BridgeName      *string           `json:"bridge_name,omitempty"`
	StaticIP        *string           `json:"static_ip,omitempty"`
	ExtraPorts      []PortMapping     `json:"extra_ports,omitempty"`
	UserData        string            `json:"user_data"`
	DefaultPassword string            `json:"default_password"`
	Tags            map[string]string `json:"tags"`
	AutoStart       bool              `json:"auto_start"`
}

type InstanceUpdate struct {
	Name            *string            `json:"name,omitempty"`
	InstanceType    *string            `json:"instance_type,omitempty"`
	VCPUs           *int64             `json:"vcpus,omitempty"`
	MemoryMB        *int64             `json:"memory_mb,omitempty"`
	DiskGB          *int64             `json:"disk_gb,omitempty"`
	SecurityGroupID *string            `json:"security_group_id,omitempty"`
	NetworkMode     *string            `json:"network_mode,omitempty"`
	BridgeName      *string            `json:"bridge_name,omitempty"`
	StaticIP        *string            `json:"static_ip,omitempty"`
	UserData        *string            `json:"user_data,omitempty"`
	DefaultPassword *string            `json:"default_password,omitempty"`
	Tags            *map[string]string `json:"tags,omitempty"`
}

type Instance struct {
	ID                string            `json:"id"`
	Name              string            `json:"name"`
	State             string            `json:"state"`
	ImageID           string            `json:"image_id"`
	ImageName         *string           `json:"image_name"`
	DefaultUser       *string           `json:"default_user"`
	InstanceType      string            `json:"instance_type"`
	VCPUs             int64             `json:"vcpus"`
	MemoryMB          int64             `json:"memory_mb"`
	DiskGB            int64             `json:"disk_gb"`
	KeyPairID         *string           `json:"key_pair_id"`
	KeyPairName       *string           `json:"key_pair_name"`
	SecurityGroupID   *string           `json:"security_group_id"`
	SecurityGroupName *string           `json:"security_group_name"`
	NetworkMode       string            `json:"network_mode"`
	BridgeName        *string           `json:"bridge_name"`
	MacAddress        *string           `json:"mac_address"`
	PrivateIP         *string           `json:"private_ip"`
	StaticIP          *string           `json:"static_ip"`
	UserData          string            `json:"user_data"`
	HasPassword       bool              `json:"has_password"`
	Tags              map[string]string `json:"tags"`
	PortMappings      []PortMapping     `json:"port_mappings"`
	SSHCommand        *string           `json:"ssh_command"`
	PID               *int64            `json:"pid"`
	ErrorMessage      *string           `json:"error_message"`
	CreatedAt         string            `json:"created_at"`
	UpdatedAt         string            `json:"updated_at"`
	LaunchedAt        *string           `json:"launched_at"`
}

func (c *Client) CreateInstance(ctx context.Context, payload InstanceCreate) (*Instance, error) {
	var out Instance
	if err := c.doRequest(ctx, http.MethodPost, "/api/instances", payload, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) GetInstance(ctx context.Context, id string) (*Instance, error) {
	var out Instance
	if err := c.doRequest(ctx, http.MethodGet, "/api/instances/"+id, nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) UpdateInstance(ctx context.Context, id string, payload InstanceUpdate) (*Instance, error) {
	var out Instance
	if err := c.doRequest(ctx, http.MethodPatch, "/api/instances/"+id, payload, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) StartInstance(ctx context.Context, id string) (*Instance, error) {
	var out Instance
	if err := c.doRequest(ctx, http.MethodPost, "/api/instances/"+id+"/start", nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) StopInstance(ctx context.Context, id string, force bool) (*Instance, error) {
	var out Instance
	path := fmt.Sprintf("/api/instances/%s/stop?force=%t", id, force)
	if err := c.doRequest(ctx, http.MethodPost, path, nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) TerminateInstance(ctx context.Context, id string, purge bool) error {
	path := fmt.Sprintf("/api/instances/%s?purge=%t", id, purge)
	return c.doRequest(ctx, http.MethodDelete, path, nil, nil)
}

// ---------------- Key Pairs ----------------

type KeyPair struct {
	ID          string `json:"id"`
	Name        string `json:"name"`
	PublicKey   string `json:"public_key"`
	Fingerprint string `json:"fingerprint"`
	CreatedAt   string `json:"created_at"`
	PrivateKey  string `json:"private_key,omitempty"`
}

func (c *Client) CreateKeyPair(ctx context.Context, name string) (*KeyPair, error) {
	var out KeyPair
	err := c.doRequest(ctx, http.MethodPost, "/api/key-pairs", map[string]string{"name": name}, &out)
	if err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) ImportKeyPair(ctx context.Context, name, publicKey string) (*KeyPair, error) {
	var out KeyPair
	err := c.doRequest(ctx, http.MethodPost, "/api/key-pairs/import", map[string]string{
		"name":       name,
		"public_key": publicKey,
	}, &out)
	if err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) ListKeyPairs(ctx context.Context) ([]KeyPair, error) {
	var out []KeyPair
	if err := c.doRequest(ctx, http.MethodGet, "/api/key-pairs", nil, &out); err != nil {
		return nil, err
	}
	return out, nil
}

func (c *Client) DeleteKeyPair(ctx context.Context, id string) error {
	return c.doRequest(ctx, http.MethodDelete, "/api/key-pairs/"+id, nil, nil)
}

// ---------------- Security Groups ----------------

type SecurityGroupRule struct {
	ID          int64  `json:"id,omitempty"`
	Protocol    string `json:"protocol"`
	GuestPort   int64  `json:"guest_port"`
	HostPort    *int64 `json:"host_port,omitempty"`
	Description string `json:"description"`
}

type SecurityGroup struct {
	ID          string              `json:"id"`
	Name        string              `json:"name"`
	Description string              `json:"description"`
	Rules       []SecurityGroupRule `json:"rules"`
	CreatedAt   string              `json:"created_at"`
}

type SecurityGroupCreate struct {
	Name        string              `json:"name"`
	Description string              `json:"description"`
	Rules       []SecurityGroupRule `json:"rules"`
}

func (c *Client) CreateSecurityGroup(ctx context.Context, payload SecurityGroupCreate) (*SecurityGroup, error) {
	var out SecurityGroup
	if err := c.doRequest(ctx, http.MethodPost, "/api/security-groups", payload, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) GetSecurityGroup(ctx context.Context, id string) (*SecurityGroup, error) {
	var out SecurityGroup
	if err := c.doRequest(ctx, http.MethodGet, "/api/security-groups/"+id, nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) UpdateSecurityGroup(ctx context.Context, id string, payload SecurityGroupCreate) (*SecurityGroup, error) {
	var out SecurityGroup
	if err := c.doRequest(ctx, http.MethodPatch, "/api/security-groups/"+id, payload, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func (c *Client) DeleteSecurityGroup(ctx context.Context, id string) error {
	return c.doRequest(ctx, http.MethodDelete, "/api/security-groups/"+id, nil, nil)
}

// ---------------- Images ----------------

type Image struct {
	ID          string  `json:"id"`
	Name        string  `json:"name"`
	Description string  `json:"description"`
	OSType      string  `json:"os_type"`
	DefaultUser string  `json:"default_user"`
	SourceURL   *string `json:"source_url"`
	LocalPath   *string `json:"local_path"`
	Format      string  `json:"format"`
	SizeBytes   int64   `json:"size_bytes"`
	Status      string  `json:"status"`
	IsBuiltin   bool    `json:"is_builtin"`
	CreatedAt   string  `json:"created_at"`
}

func (c *Client) ListImages(ctx context.Context) ([]Image, error) {
	var out []Image
	if err := c.doRequest(ctx, http.MethodGet, "/api/images", nil, &out); err != nil {
		return nil, err
	}
	return out, nil
}

func (c *Client) GetImage(ctx context.Context, id string) (*Image, error) {
	var out Image
	if err := c.doRequest(ctx, http.MethodGet, "/api/images/"+id, nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}
