package provider

import (
	"context"
	"fmt"
	"strings"

	"github.com/hashicorp/terraform-plugin-framework/datasource"
	"github.com/hashicorp/terraform-plugin-framework/datasource/schema"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/localcloud/terraform-provider-localcloud/internal/client"
)

var _ datasource.DataSource = &ImageDataSource{}

type ImageDataSource struct {
	client *client.Client
}

type ImageDataSourceModel struct {
	ID          types.String `tfsdk:"id"`
	Name        types.String `tfsdk:"name"`
	OSType      types.String `tfsdk:"os_type"`
	DefaultUser types.String `tfsdk:"default_user"`
	Format      types.String `tfsdk:"format"`
	Status      types.String `tfsdk:"status"`
	SizeBytes   types.Int64  `tfsdk:"size_bytes"`
}

func NewImageDataSource() datasource.DataSource {
	return &ImageDataSource{}
}

func (d *ImageDataSource) Metadata(_ context.Context, req datasource.MetadataRequest, resp *datasource.MetadataResponse) {
	resp.TypeName = req.ProviderTypeName + "_image"
}

func (d *ImageDataSource) Schema(_ context.Context, _ datasource.SchemaRequest, resp *datasource.SchemaResponse) {
	resp.Schema = schema.Schema{
		Description: "Looks up a LocalCloud EC2 AMI/image by ID or name.",
		Attributes: map[string]schema.Attribute{
			"id": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Description: "Exact AMI ID (e.g. ami-alpine321).",
			},
			"name": schema.StringAttribute{
				Optional:    true,
				Computed:    true,
				Description: "Case-insensitive image name filter (used when id is omitted).",
			},
			"os_type": schema.StringAttribute{
				Computed: true,
			},
			"default_user": schema.StringAttribute{
				Computed: true,
			},
			"format": schema.StringAttribute{
				Computed: true,
			},
			"status": schema.StringAttribute{
				Computed: true,
			},
			"size_bytes": schema.Int64Attribute{
				Computed: true,
			},
		},
	}
}

func (d *ImageDataSource) Configure(_ context.Context, req datasource.ConfigureRequest, resp *datasource.ConfigureResponse) {
	if req.ProviderData == nil {
		return
	}
	c, ok := req.ProviderData.(*client.Client)
	if !ok {
		resp.Diagnostics.AddError("Unexpected Provider Data", fmt.Sprintf("Expected *client.Client, got %T", req.ProviderData))
		return
	}
	d.client = c
}

func (d *ImageDataSource) Read(ctx context.Context, req datasource.ReadRequest, resp *datasource.ReadResponse) {
	var config ImageDataSourceModel
	resp.Diagnostics.Append(req.Config.Get(ctx, &config)...)
	if resp.Diagnostics.HasError() {
		return
	}

	var matched *client.Image
	if !config.ID.IsNull() && config.ID.ValueString() != "" {
		img, err := d.client.GetImage(ctx, config.ID.ValueString())
		if err != nil {
			resp.Diagnostics.AddError("Failed to find image by ID", err.Error())
			return
		}
		matched = img
	} else if !config.Name.IsNull() && config.Name.ValueString() != "" {
		imgs, err := d.client.ListImages(ctx)
		if err != nil {
			resp.Diagnostics.AddError("Failed to list images", err.Error())
			return
		}
		needle := strings.ToLower(config.Name.ValueString())
		for i := range imgs {
			if strings.Contains(strings.ToLower(imgs[i].Name), needle) {
				matched = &imgs[i]
				break
			}
		}
		if matched == nil {
			resp.Diagnostics.AddError("Image not found", fmt.Sprintf("No image matching name %q found", config.Name.ValueString()))
			return
		}
	} else {
		resp.Diagnostics.AddError("Invalid query", "Specify either 'id' or 'name' for data.localcloud_image.")
		return
	}

	config.ID = types.StringValue(matched.ID)
	config.Name = types.StringValue(matched.Name)
	config.OSType = types.StringValue(matched.OSType)
	config.DefaultUser = types.StringValue(matched.DefaultUser)
	config.Format = types.StringValue(matched.Format)
	config.Status = types.StringValue(matched.Status)
	config.SizeBytes = types.Int64Value(matched.SizeBytes)

	resp.Diagnostics.Append(resp.State.Set(ctx, &config)...)
}
