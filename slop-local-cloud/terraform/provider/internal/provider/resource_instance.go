package provider

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/hashicorp/terraform-plugin-framework/diag"
	"github.com/hashicorp/terraform-plugin-framework/path"
	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/booldefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/int64default"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/planmodifier"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringdefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringplanmodifier"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/localcloud/terraform-provider-localcloud/internal/client"
)

var (
	_ resource.Resource                = &InstanceResource{}
	_ resource.ResourceWithImportState = &InstanceResource{}
)

type InstanceResource struct {
	client *client.Client
}

type InstanceResourceModel struct {
	ID               types.String `tfsdk:"id"`
	Name             types.String `tfsdk:"name"`
	ImageID          types.String `tfsdk:"image_id"`
	InstanceType     types.String `tfsdk:"instance_type"`
	VCPUs            types.Int64  `tfsdk:"vcpus"`
	MemoryMB         types.Int64  `tfsdk:"memory_mb"`
	DiskGB           types.Int64  `tfsdk:"disk_gb"`
	State            types.String `tfsdk:"state"`
	KeyPairID        types.String `tfsdk:"key_pair_id"`
	SecurityGroupID  types.String `tfsdk:"security_group_id"`
	NetworkMode      types.String `tfsdk:"network_mode"`
	BridgeName       types.String `tfsdk:"bridge_name"`
	StaticIP         types.String `tfsdk:"static_ip"`
	UserData         types.String `tfsdk:"user_data"`
	DefaultPassword  types.String `tfsdk:"default_password"`
	Tags             types.Map    `tfsdk:"tags"`
	WaitForIP        types.Bool   `tfsdk:"wait_for_ip"`
	WaitForIPTimeout types.Int64  `tfsdk:"wait_for_ip_timeout"`

	// Computed read-only attributes
	PrivateIP   types.String `tfsdk:"private_ip"`
	MacAddress  types.String `tfsdk:"mac_address"`
	SSHCommand  types.String `tfsdk:"ssh_command"`
	DefaultUser types.String `tfsdk:"default_user"`
	ImageName   types.String `tfsdk:"image_name"`
	PID         types.Int64  `tfsdk:"pid"`
	CreatedAt   types.String `tfsdk:"created_at"`
}

func NewInstanceResource() resource.Resource {
	return &InstanceResource{}
}

func (r *InstanceResource) Metadata(_ context.Context, req resource.MetadataRequest, resp *resource.MetadataResponse) {
	resp.TypeName = req.ProviderTypeName + "_instance"
}

func (r *InstanceResource) Schema(_ context.Context, _ resource.SchemaRequest, resp *resource.SchemaResponse) {
	resp.Schema = schema.Schema{
		Description: "Manages a LocalCloud EC2 QEMU/KVM virtual machine instance.",
		Attributes: map[string]schema.Attribute{
			"id": schema.StringAttribute{
				Computed:    true,
				Description: "EC2-style instance ID (e.g. i-a1b2c3d4).",
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
			},
			"name": schema.StringAttribute{
				Required:    true,
				Description: "Human-readable name and cloud-init hostname for the VM.",
			},
			"image_id": schema.StringAttribute{
				Required:    true,
				Description: "AMI / image ID to boot from (must already be downloaded/available).",
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.RequiresReplace(),
				},
			},
			"instance_type": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Default:     stringdefault.StaticString("t3.micro"),
				Description: "Instance type preset (t3.nano, t3.micro, t3.small, t3.medium, t3.large).",
			},
			"vcpus": schema.Int64Attribute{
				Optional:    true,
				Computed:    true,
				Description: "Number of vCPUs (defaults to instance_type preset).",
			},
			"memory_mb": schema.Int64Attribute{
				Optional:    true,
				Computed:    true,
				Description: "RAM in MiB (defaults to instance_type preset).",
			},
			"disk_gb": schema.Int64Attribute{
				Optional:    true,
				Computed:    true,
				Description: "Root disk size in GB (grow-only on update).",
			},
			"state": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Default:     stringdefault.StaticString("running"),
				Description: "Desired power state: 'running' or 'stopped'.",
			},
			"key_pair_id": schema.StringAttribute{
				Optional:    true,
				Description: "SSH key pair ID injected via cloud-init.",
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.RequiresReplace(),
				},
			},
			"security_group_id": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Description: "Security group ID (defaults to sg-default).",
			},
			"network_mode": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Description: "Networking mode: 'bridge' (direct internal IP on virbr0) or 'user' (SLIRP NAT). Defaults to 'bridge' when available.",
			},
			"bridge_name": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Description: "Host Linux bridge name when network_mode = 'bridge' (e.g. virbr0).",
			},
			"static_ip": schema.StringAttribute{
				Optional:    true,
				Description: "Optional static IPv4 on the bridge subnet (e.g. 192.168.122.50). Leave unset for DHCP.",
			},
			"user_data": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Default:     stringdefault.StaticString(""),
				Description: "Cloud-init user-data (shell script or #cloud-config YAML).",
			},
			"default_password": schema.StringAttribute{
				Optional:    true,
				Sensitive:   true,
				Description: "Optional console/SSH password configured via cloud-init.",
			},
			"tags": schema.MapAttribute{
				Optional:    true,
				Computed:    true,
				ElementType: types.StringType,
				Description: "Key-value tags attached to the instance.",
			},
			"wait_for_ip": schema.BoolAttribute{
				Optional:    true,
				Computed:    true,
				Default:     booldefault.StaticBool(false),
				Description: "Wait for a live DHCP private_ip after launching a bridged VM.",
			},
			"wait_for_ip_timeout": schema.Int64Attribute{
				Optional:    true,
				Computed:    true,
				Default:     int64default.StaticInt64(25),
				Description: "Seconds to wait for DHCP private_ip when wait_for_ip = true.",
			},

			// Read-only computed fields
			"private_ip": schema.StringAttribute{
				Computed:    true,
				Description: "Private IPv4 address of the instance (discovered from bridge DHCP/ARP or static_ip).",
			},
			"mac_address": schema.StringAttribute{
				Computed:    true,
				Description: "MAC address assigned to the VM's VirtIO NIC.",
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
			},
			"ssh_command": schema.StringAttribute{
				Computed:    true,
				Description: "Ready-to-use SSH command to connect to the instance.",
			},
			"default_user": schema.StringAttribute{
				Computed:    true,
				Description: "Default OS username for the selected AMI.",
			},
			"image_name": schema.StringAttribute{
				Computed:    true,
				Description: "Display name of the AMI.",
			},
			"pid": schema.Int64Attribute{
				Computed:    true,
				Description: "Host QEMU process ID when running.",
			},
			"created_at": schema.StringAttribute{
				Computed:    true,
				Description: "Creation timestamp (UTC ISO-8601).",
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
			},
		},
	}
}

func (r *InstanceResource) Configure(_ context.Context, req resource.ConfigureRequest, resp *resource.ConfigureResponse) {
	if req.ProviderData == nil {
		return
	}
	c, ok := req.ProviderData.(*client.Client)
	if !ok {
		resp.Diagnostics.AddError("Unexpected Provider Data", fmt.Sprintf("Expected *client.Client, got %T", req.ProviderData))
		return
	}
	r.client = c
}

func (r *InstanceResource) Create(ctx context.Context, req resource.CreateRequest, resp *resource.CreateResponse) {
	var plan InstanceResourceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}

	tags := map[string]string{}
	if !plan.Tags.IsNull() && !plan.Tags.IsUnknown() {
		resp.Diagnostics.Append(plan.Tags.ElementsAs(ctx, &tags, false)...)
		if resp.Diagnostics.HasError() {
			return
		}
	}

	netMode := "auto"
	if !plan.NetworkMode.IsNull() && !plan.NetworkMode.IsUnknown() && plan.NetworkMode.ValueString() != "" {
		netMode = plan.NetworkMode.ValueString()
	}

	sgID := "sg-default"
	var sgPtr *string
	if !plan.SecurityGroupID.IsNull() && !plan.SecurityGroupID.IsUnknown() {
		v := plan.SecurityGroupID.ValueString()
		sgPtr = &v
	} else {
		sgPtr = &sgID
	}

	desiredState := "running"
	if !plan.State.IsNull() && !plan.State.IsUnknown() && plan.State.ValueString() != "" {
		desiredState = plan.State.ValueString()
	}

	payload := client.InstanceCreate{
		Name:            plan.Name.ValueString(),
		ImageID:         plan.ImageID.ValueString(),
		InstanceType:    plan.InstanceType.ValueString(),
		VCPUs:           int64Ptr(plan.VCPUs),
		MemoryMB:        int64Ptr(plan.MemoryMB),
		DiskGB:          int64Ptr(plan.DiskGB),
		KeyPairID:       stringPtr(plan.KeyPairID),
		SecurityGroupID: sgPtr,
		NetworkMode:     netMode,
		BridgeName:      stringPtr(plan.BridgeName),
		StaticIP:        stringPtr(plan.StaticIP),
		UserData:        plan.UserData.ValueString(),
		DefaultPassword: plan.DefaultPassword.ValueString(),
		Tags:            tags,
		AutoStart:       desiredState == "running",
	}

	inst, err := r.client.CreateInstance(ctx, payload)
	if err != nil {
		resp.Diagnostics.AddError("Failed to create LocalCloud instance", err.Error())
		return
	}

	if plan.WaitForIP.ValueBool() && inst.State == "running" && inst.NetworkMode == "bridge" && (inst.PrivateIP == nil || *inst.PrivateIP == "") {
		timeoutSec := plan.WaitForIPTimeout.ValueInt64()
		if timeoutSec <= 0 {
			timeoutSec = 25
		}
		inst = r.waitForPrivateIP(ctx, inst, time.Duration(timeoutSec)*time.Second, &resp.Diagnostics)
	}

	resp.Diagnostics.Append(applyInstanceToModel(ctx, inst, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, &plan)...)
}

func (r *InstanceResource) Read(ctx context.Context, req resource.ReadRequest, resp *resource.ReadResponse) {
	var state InstanceResourceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	inst, err := r.client.GetInstance(ctx, state.ID.ValueString())
	if err != nil {
		if errors.Is(err, client.ErrNotFound) {
			resp.State.RemoveResource(ctx)
			return
		}
		resp.Diagnostics.AddError("Failed to read LocalCloud instance", err.Error())
		return
	}

	if inst.State == "terminated" {
		resp.State.RemoveResource(ctx)
		return
	}

	resp.Diagnostics.Append(applyInstanceToModel(ctx, inst, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, &state)...)
}

func (r *InstanceResource) Update(ctx context.Context, req resource.UpdateRequest, resp *resource.UpdateResponse) {
	var plan, state InstanceResourceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	id := state.ID.ValueString()

	hardwareChanged := !plan.InstanceType.Equal(state.InstanceType) ||
		(!plan.VCPUs.IsUnknown() && !plan.VCPUs.Equal(state.VCPUs)) ||
		(!plan.MemoryMB.IsUnknown() && !plan.MemoryMB.Equal(state.MemoryMB)) ||
		(!plan.DiskGB.IsUnknown() && !plan.DiskGB.Equal(state.DiskGB)) ||
		(!plan.SecurityGroupID.IsUnknown() && !plan.SecurityGroupID.Equal(state.SecurityGroupID)) ||
		(!plan.NetworkMode.IsUnknown() && !plan.NetworkMode.Equal(state.NetworkMode)) ||
		(!plan.BridgeName.IsUnknown() && !plan.BridgeName.Equal(state.BridgeName)) ||
		!plan.StaticIP.Equal(state.StaticIP) ||
		!plan.UserData.Equal(state.UserData) ||
		!plan.DefaultPassword.Equal(state.DefaultPassword)

	metadataChanged := !plan.Name.Equal(state.Name) || !plan.Tags.Equal(state.Tags)

	current, err := r.client.GetInstance(ctx, id)
	if err != nil {
		resp.Diagnostics.AddError("Failed to fetch instance before update", err.Error())
		return
	}

	// Stop the VM automatically if hardware/network/cloud-init settings changed
	if hardwareChanged && current.State == "running" {
		current, err = r.client.StopInstance(ctx, id, false)
		if err != nil {
			resp.Diagnostics.AddError("Failed to stop instance for hardware update", err.Error())
			return
		}
	}

	if hardwareChanged || metadataChanged {
		upd := client.InstanceUpdate{}
		if !plan.Name.Equal(state.Name) {
			v := plan.Name.ValueString()
			upd.Name = &v
		}
		if !plan.Tags.Equal(state.Tags) {
			tags := map[string]string{}
			if !plan.Tags.IsNull() && !plan.Tags.IsUnknown() {
				resp.Diagnostics.Append(plan.Tags.ElementsAs(ctx, &tags, false)...)
				if resp.Diagnostics.HasError() {
					return
				}
			}
			upd.Tags = &tags
		}
		if hardwareChanged {
			if !plan.InstanceType.Equal(state.InstanceType) {
				v := plan.InstanceType.ValueString()
				upd.InstanceType = &v
			}
			if !plan.VCPUs.IsNull() && !plan.VCPUs.IsUnknown() && !plan.VCPUs.Equal(state.VCPUs) {
				upd.VCPUs = int64Ptr(plan.VCPUs)
			}
			if !plan.MemoryMB.IsNull() && !plan.MemoryMB.IsUnknown() && !plan.MemoryMB.Equal(state.MemoryMB) {
				upd.MemoryMB = int64Ptr(plan.MemoryMB)
			}
			if !plan.DiskGB.IsNull() && !plan.DiskGB.IsUnknown() && !plan.DiskGB.Equal(state.DiskGB) {
				upd.DiskGB = int64Ptr(plan.DiskGB)
			}
			if !plan.SecurityGroupID.IsNull() && !plan.SecurityGroupID.IsUnknown() && !plan.SecurityGroupID.Equal(state.SecurityGroupID) {
				upd.SecurityGroupID = stringPtr(plan.SecurityGroupID)
			}
			if !plan.NetworkMode.IsNull() && !plan.NetworkMode.IsUnknown() && !plan.NetworkMode.Equal(state.NetworkMode) {
				upd.NetworkMode = stringPtr(plan.NetworkMode)
			}
			if !plan.BridgeName.IsNull() && !plan.BridgeName.IsUnknown() && !plan.BridgeName.Equal(state.BridgeName) {
				upd.BridgeName = stringPtr(plan.BridgeName)
			}
			if !plan.StaticIP.Equal(state.StaticIP) {
				v := ""
				if !plan.StaticIP.IsNull() {
					v = plan.StaticIP.ValueString()
				}
				upd.StaticIP = &v
			}
			if !plan.UserData.Equal(state.UserData) {
				v := plan.UserData.ValueString()
				upd.UserData = &v
			}
			if !plan.DefaultPassword.Equal(state.DefaultPassword) {
				v := plan.DefaultPassword.ValueString()
				upd.DefaultPassword = &v
			}
		}

		current, err = r.client.UpdateInstance(ctx, id, upd)
		if err != nil {
			resp.Diagnostics.AddError("Failed to update LocalCloud instance", err.Error())
			return
		}
	}

	desiredState := plan.State.ValueString()
	if desiredState == "running" && current.State != "running" {
		current, err = r.client.StartInstance(ctx, id)
		if err != nil {
			resp.Diagnostics.AddError("Failed to start LocalCloud instance", err.Error())
			return
		}
	} else if desiredState == "stopped" && current.State == "running" {
		current, err = r.client.StopInstance(ctx, id, false)
		if err != nil {
			resp.Diagnostics.AddError("Failed to stop LocalCloud instance", err.Error())
			return
		}
	}

	if plan.WaitForIP.ValueBool() && current.State == "running" && current.NetworkMode == "bridge" && (current.PrivateIP == nil || *current.PrivateIP == "") {
		timeoutSec := plan.WaitForIPTimeout.ValueInt64()
		if timeoutSec <= 0 {
			timeoutSec = 25
		}
		current = r.waitForPrivateIP(ctx, current, time.Duration(timeoutSec)*time.Second, &resp.Diagnostics)
	}

	resp.Diagnostics.Append(applyInstanceToModel(ctx, current, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, &plan)...)
}

func (r *InstanceResource) Delete(ctx context.Context, req resource.DeleteRequest, resp *resource.DeleteResponse) {
	var state InstanceResourceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	err := r.client.TerminateInstance(ctx, state.ID.ValueString(), true)
	if err != nil && !errors.Is(err, client.ErrNotFound) {
		resp.Diagnostics.AddError("Failed to terminate LocalCloud instance", err.Error())
	}
}

func (r *InstanceResource) ImportState(ctx context.Context, req resource.ImportStateRequest, resp *resource.ImportStateResponse) {
	resource.ImportStatePassthroughID(ctx, path.Root("id"), req, resp)
}

func (r *InstanceResource) waitForPrivateIP(ctx context.Context, inst *client.Instance, timeout time.Duration, diags *diag.Diagnostics) *client.Instance {
	deadline := time.Now().Add(timeout)
	latest := inst
	for time.Now().Before(deadline) {
		select {
		case <-ctx.Done():
			return latest
		case <-time.After(1 * time.Second):
		}
		refreshed, err := r.client.GetInstance(ctx, inst.ID)
		if err != nil {
			continue
		}
		latest = refreshed
		if latest.PrivateIP != nil && *latest.PrivateIP != "" {
			return latest
		}
	}
	diags.AddWarning(
		"Timed out waiting for DHCP Private IP",
		fmt.Sprintf("Instance %s (%s) is running, but did not report a DHCP IP within %s. Run 'terraform refresh' once the guest finishes booting.", inst.Name, inst.ID, timeout),
	)
	return latest
}

func applyInstanceToModel(ctx context.Context, inst *client.Instance, m *InstanceResourceModel) diag.Diagnostics {
	var diags diag.Diagnostics

	m.ID = types.StringValue(inst.ID)
	m.Name = types.StringValue(inst.Name)
	m.ImageID = types.StringValue(inst.ImageID)
	m.InstanceType = types.StringValue(inst.InstanceType)
	m.VCPUs = types.Int64Value(inst.VCPUs)
	m.MemoryMB = types.Int64Value(inst.MemoryMB)
	m.DiskGB = types.Int64Value(inst.DiskGB)
	m.State = types.StringValue(inst.State)
	m.NetworkMode = types.StringValue(inst.NetworkMode)
	m.UserData = types.StringValue(inst.UserData)
	m.CreatedAt = types.StringValue(inst.CreatedAt)

	m.KeyPairID = types.StringPointerValue(inst.KeyPairID)
	m.SecurityGroupID = types.StringPointerValue(inst.SecurityGroupID)
	m.BridgeName = types.StringPointerValue(inst.BridgeName)
	m.StaticIP = types.StringPointerValue(inst.StaticIP)
	m.PrivateIP = types.StringPointerValue(inst.PrivateIP)
	m.MacAddress = types.StringPointerValue(inst.MacAddress)
	m.SSHCommand = types.StringPointerValue(inst.SSHCommand)
	m.DefaultUser = types.StringPointerValue(inst.DefaultUser)
	m.ImageName = types.StringPointerValue(inst.ImageName)
	m.PID = types.Int64PointerValue(inst.PID)

	if inst.Tags == nil {
		inst.Tags = map[string]string{}
	}
	tagsMap, d := types.MapValueFrom(ctx, types.StringType, inst.Tags)
	diags.Append(d...)
	m.Tags = tagsMap

	// Ensure defaults are populated during import
	if m.WaitForIP.IsNull() || m.WaitForIP.IsUnknown() {
		m.WaitForIP = types.BoolValue(false)
	}
	if m.WaitForIPTimeout.IsNull() || m.WaitForIPTimeout.IsUnknown() {
		m.WaitForIPTimeout = types.Int64Value(25)
	}

	return diags
}

func stringPtr(v types.String) *string {
	if v.IsNull() || v.IsUnknown() {
		return nil
	}
	s := v.ValueString()
	return &s
}

func int64Ptr(v types.Int64) *int64 {
	if v.IsNull() || v.IsUnknown() {
		return nil
	}
	i := v.ValueInt64()
	return &i
}
