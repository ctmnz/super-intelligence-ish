package provider

import (
	"context"
	"errors"
	"fmt"

	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/planmodifier"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringdefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringplanmodifier"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/localcloud/terraform-provider-localcloud/internal/client"
)

var _ resource.Resource = &SecurityGroupResource{}

type SecurityGroupResource struct {
	client *client.Client
}

type SecurityGroupRuleModel struct {
	Protocol    types.String `tfsdk:"protocol"`
	GuestPort   types.Int64  `tfsdk:"guest_port"`
	HostPort    types.Int64  `tfsdk:"host_port"`
	Description types.String `tfsdk:"description"`
}

type SecurityGroupResourceModel struct {
	ID          types.String             `tfsdk:"id"`
	Name        types.String             `tfsdk:"name"`
	Description types.String             `tfsdk:"description"`
	Rules       []SecurityGroupRuleModel `tfsdk:"rules"`
	CreatedAt   types.String             `tfsdk:"created_at"`
}

func NewSecurityGroupResource() resource.Resource {
	return &SecurityGroupResource{}
}

func (r *SecurityGroupResource) Metadata(_ context.Context, req resource.MetadataRequest, resp *resource.MetadataResponse) {
	resp.TypeName = req.ProviderTypeName + "_security_group"
}

func (r *SecurityGroupResource) Schema(_ context.Context, _ resource.SchemaRequest, resp *resource.SchemaResponse) {
	resp.Schema = schema.Schema{
		Description: "Manages a LocalCloud EC2 security group (port forwarding rules profile).",
		Attributes: map[string]schema.Attribute{
			"id": schema.StringAttribute{
				Computed: true,
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
			},
			"name": schema.StringAttribute{
				Required:    true,
				Description: "Unique name of the security group.",
			},
			"description": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Default:     stringdefault.StaticString(""),
				Description: "Human-readable description of the security group.",
			},
			"rules": schema.ListNestedAttribute{
				Optional:    true,
				Description: "List of port forwarding rules.",
				NestedObject: schema.NestedAttributeObject{
					Attributes: map[string]schema.Attribute{
						"protocol": schema.StringAttribute{
							Optional: true,
							Computed: true,
							Default:  stringdefault.StaticString("tcp"),
						},
						"guest_port": schema.Int64Attribute{
							Required: true,
						},
						"host_port": schema.Int64Attribute{
							Optional: true,
						},
						"description": schema.StringAttribute{
							Optional: true,
							Computed: true,
							Default:  stringdefault.StaticString(""),
						},
					},
				},
			},
			"created_at": schema.StringAttribute{
				Computed: true,
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
			},
		},
	}
}

func (r *SecurityGroupResource) Configure(_ context.Context, req resource.ConfigureRequest, resp *resource.ConfigureResponse) {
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

func toClientRules(models []SecurityGroupRuleModel) []client.SecurityGroupRule {
	out := make([]client.SecurityGroupRule, 0, len(models))
	for _, m := range models {
		proto := "tcp"
		if !m.Protocol.IsNull() && !m.Protocol.IsUnknown() && m.Protocol.ValueString() != "" {
			proto = m.Protocol.ValueString()
		}
		out = append(out, client.SecurityGroupRule{
			Protocol:    proto,
			GuestPort:   m.GuestPort.ValueInt64(),
			HostPort:    int64Ptr(m.HostPort),
			Description: m.Description.ValueString(),
		})
	}
	return out
}

func applySecurityGroupToModel(sg *client.SecurityGroup, m *SecurityGroupResourceModel) {
	m.ID = types.StringValue(sg.ID)
	m.Name = types.StringValue(sg.Name)
	m.Description = types.StringValue(sg.Description)
	m.CreatedAt = types.StringValue(sg.CreatedAt)

	if len(sg.Rules) == 0 && m.Rules == nil {
		return
	}
	rules := make([]SecurityGroupRuleModel, 0, len(sg.Rules))
	for _, r := range sg.Rules {
		rules = append(rules, SecurityGroupRuleModel{
			Protocol:    types.StringValue(r.Protocol),
			GuestPort:   types.Int64Value(r.GuestPort),
			HostPort:    types.Int64PointerValue(r.HostPort),
			Description: types.StringValue(r.Description),
		})
	}
	m.Rules = rules
}

func (r *SecurityGroupResource) Create(ctx context.Context, req resource.CreateRequest, resp *resource.CreateResponse) {
	var plan SecurityGroupResourceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}

	sg, err := r.client.CreateSecurityGroup(ctx, client.SecurityGroupCreate{
		Name:        plan.Name.ValueString(),
		Description: plan.Description.ValueString(),
		Rules:       toClientRules(plan.Rules),
	})
	if err != nil {
		resp.Diagnostics.AddError("Failed to create security group", err.Error())
		return
	}

	applySecurityGroupToModel(sg, &plan)
	resp.Diagnostics.Append(resp.State.Set(ctx, &plan)...)
}

func (r *SecurityGroupResource) Read(ctx context.Context, req resource.ReadRequest, resp *resource.ReadResponse) {
	var state SecurityGroupResourceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	sg, err := r.client.GetSecurityGroup(ctx, state.ID.ValueString())
	if err != nil {
		if errors.Is(err, client.ErrNotFound) {
			resp.State.RemoveResource(ctx)
			return
		}
		resp.Diagnostics.AddError("Failed to read security group", err.Error())
		return
	}

	applySecurityGroupToModel(sg, &state)
	resp.Diagnostics.Append(resp.State.Set(ctx, &state)...)
}

func (r *SecurityGroupResource) Update(ctx context.Context, req resource.UpdateRequest, resp *resource.UpdateResponse) {
	var plan, state SecurityGroupResourceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	sg, err := r.client.UpdateSecurityGroup(ctx, state.ID.ValueString(), client.SecurityGroupCreate{
		Name:        plan.Name.ValueString(),
		Description: plan.Description.ValueString(),
		Rules:       toClientRules(plan.Rules),
	})
	if err != nil {
		resp.Diagnostics.AddError("Failed to update security group", err.Error())
		return
	}

	applySecurityGroupToModel(sg, &plan)
	resp.Diagnostics.Append(resp.State.Set(ctx, &plan)...)
}

func (r *SecurityGroupResource) Delete(ctx context.Context, req resource.DeleteRequest, resp *resource.DeleteResponse) {
	var state SecurityGroupResourceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	err := r.client.DeleteSecurityGroup(ctx, state.ID.ValueString())
	if err != nil && !errors.Is(err, client.ErrNotFound) {
		resp.Diagnostics.AddError("Failed to delete security group", err.Error())
	}
}
