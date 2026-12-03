package provider

import (
	"context"
	"os"

	"github.com/hashicorp/terraform-plugin-framework/datasource"
	"github.com/hashicorp/terraform-plugin-framework/provider"
	"github.com/hashicorp/terraform-plugin-framework/provider/schema"
	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/localcloud/terraform-provider-localcloud/internal/client"
)

var _ provider.Provider = &LocalCloudProvider{}

type LocalCloudProvider struct {
	version string
}

type LocalCloudProviderModel struct {
	Endpoint types.String `tfsdk:"endpoint"`
}

func New(version string) func() provider.Provider {
	return func() provider.Provider {
		return &LocalCloudProvider{
			version: version,
		}
	}
}

func (p *LocalCloudProvider) Metadata(_ context.Context, _ provider.MetadataRequest, resp *provider.MetadataResponse) {
	resp.TypeName = "localcloud"
	resp.Version = p.version
}

func (p *LocalCloudProvider) Schema(_ context.Context, _ provider.SchemaRequest, resp *provider.SchemaResponse) {
	resp.Schema = schema.Schema{
		Description: "Manage local QEMU/KVM virtual machines via the LocalCloud EC2 FastAPI service.",
		Attributes: map[string]schema.Attribute{
			"endpoint": schema.StringAttribute{
				Optional:    true,
				Description: "Base URL of the LocalCloud EC2 API (defaults to LOCAL_CLOUD_ENDPOINT env var or http://127.0.0.1:8000).",
			},
		},
	}
}

func (p *LocalCloudProvider) Configure(ctx context.Context, req provider.ConfigureRequest, resp *provider.ConfigureResponse) {
	var data LocalCloudProviderModel
	resp.Diagnostics.Append(req.Config.Get(ctx, &data)...)
	if resp.Diagnostics.HasError() {
		return
	}

	endpoint := os.Getenv("LOCAL_CLOUD_ENDPOINT")
	if !data.Endpoint.IsNull() && !data.Endpoint.IsUnknown() && data.Endpoint.ValueString() != "" {
		endpoint = data.Endpoint.ValueString()
	}
	if endpoint == "" {
		endpoint = "http://127.0.0.1:8000"
	}

	apiClient := client.New(endpoint)
	resp.DataSourceData = apiClient
	resp.ResourceData = apiClient
}

func (p *LocalCloudProvider) Resources(_ context.Context) []func() resource.Resource {
	return []func() resource.Resource{
		NewInstanceResource,
		NewKeyPairResource,
		NewSecurityGroupResource,
	}
}

func (p *LocalCloudProvider) DataSources(_ context.Context) []func() datasource.DataSource {
	return []func() datasource.DataSource{
		NewImageDataSource,
	}
}
