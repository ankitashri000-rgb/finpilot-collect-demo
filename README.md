
### Deploying

`infra/bicep/main.bicep` is a reference Bicep template for Azure Container Apps. Replace the `YOUR-...` placeholders (resource group, container environment, registry, vault, model endpoint) with your own resources. Build the image from the `Dockerfile`, push it to your registry, and deploy the template.
