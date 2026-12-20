@description('Deploy the FinPilot Collect container, reusing the shared infrastructure.')
param location string = 'westeurope'
param appName string = 'finpilot-collect'
param environmentName string = 'YOUR-CONTAINER-ENV'
param registryName string = 'YOUR-ACR'
param identityName string = '${appName}-identity'
param image string
param vaultUrl string = 'https://YOUR-VAULT.vault.azure.net'
param secretPrefix string = '${appName}-'
param storageName string = '${appName}-storage'
@description('Keep one replica warm during rehearsals and demo day; set 0 afterwards to scale to zero.')
@minValue(0)
@maxValue(1)
param minReplicas int = 1
param inputPricePerMillion string = '2.00'
param cachedInputPricePerMillion string = '0.10'
param outputPricePerMillion string = '10.00'
param defaultTokenLimit string = '3000000'
param teamsAutoPost string = '1'
@allowed(['0', 'quickstart', 'rest'])
param netsuiteDemoRead string = '0'
param useCreatioMock bool = false
param creatioSqlServer string = 'YOUR-SQL-SERVER.database.windows.net'
param creatioSqlDatabase string = 'YOUR-DB'
param creatioSqlSchema string = 'finpilot_creatio_mock'
param creatioSqlUser string = ''
resource env 'Microsoft.App/managedEnvironments@2024-03-01' existing = { name: environmentName }
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = { name: identityName }
resource app 'Microsoft.App/containerApps@2025-01-01' = {
 name: appName
 location: location
 identity: { type: 'UserAssigned', userAssignedIdentities: { '${identity.id}': {} } }
 properties: {
  managedEnvironmentId: env.id
  workloadProfileName: 'Consumption'
  configuration: {
   activeRevisionsMode: 'Single'
   ingress: { external: true, targetPort: 8000, transport: 'auto', allowInsecure: false }
   registries: [{ server: '${registryName}.azurecr.io', identity: identity.id }]
  }
  template: {
   containers: [{
    name: 'finpilot-collect'
    image: image
    resources: { cpu: json('0.25'), memory: '0.5Gi' }
    env: [
     { name: 'KEY_VAULT_URL', value: vaultUrl }
     { name: 'KEY_VAULT_SECRET_PREFIX', value: secretPrefix }
     { name: 'KEY_VAULT_ALLOW_SET', value: 'false' }
     { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
     { name: 'AZURE_OPENAI_ENDPOINT', value: 'https://YOUR-RESOURCE.services.ai.azure.com/openai/v1' }
     { name: 'AZURE_OPENAI_DEPLOYMENT', value: 'gpt-6.2-sol' }
     { name: 'FINPILOT_SYNTHETIC_DEMO', value: '1' }
     { name: 'NETSUITE_WRITES_ENABLED', value: 'false' }
     { name: 'NETSUITE_ENVIRONMENT', value: 'sandbox' }
     { name: 'FINPILOT_NETSUITE_DEMO_READ', value: netsuiteDemoRead }
     { name: 'USE_CREATIO_DATA', value: useCreatioMock ? '1' : '0' }
     { name: 'CREATIO_SQL_SERVER', value: creatioSqlServer }
     { name: 'CREATIO_SQL_DB', value: creatioSqlDatabase }
     { name: 'CREATIO_SQL_SCHEMA', value: creatioSqlSchema }
     { name: 'CREATIO_SQL_USER', value: creatioSqlUser }
     { name: 'O2C_DB_PATH', value: '/data/finpilot-collect.sqlite3' }
     { name: 'INPUT_PRICE_PER_MILLION', value: inputPricePerMillion }
     { name: 'CACHED_INPUT_PRICE_PER_MILLION', value: cachedInputPricePerMillion }
     { name: 'OUTPUT_PRICE_PER_MILLION', value: outputPricePerMillion }
     { name: 'PRICE_LABEL', value: 'GPT-6.2 Sol, short context, Global Standard, West Europe' }
     { name: 'PRICE_SOURCE', value: 'Azure Retail Prices API, effective 2026-11-01' }
     { name: 'DEFAULT_TOKEN_LIMIT', value: defaultTokenLimit }
     { name: 'HOSTING_MONTHLY_USD', value: '7.78' }
     { name: 'TEAMS_AUTO_POST', value: teamsAutoPost }
     { name: 'PUBLIC_APP_URL', value: 'https://${appName}.${env.properties.defaultDomain}' }
    ]
    volumeMounts: [{ volumeName: 'collect-data', mountPath: '/data' }]
    probes: [
     { type: 'Startup', httpGet: { path: '/api/v1/health', port: 8000 }, initialDelaySeconds: 10, periodSeconds: 10, failureThreshold: 30 }
     { type: 'Readiness', httpGet: { path: '/api/v1/health', port: 8000 }, initialDelaySeconds: 5, periodSeconds: 10 }
    ]
   }]
   volumes: [{ name: 'collect-data', storageType: 'AzureFile', storageName: storageName, mountOptions: 'uid=10001,gid=10001,dir_mode=0700,file_mode=0600,nobrl,cache=none' }]
   scale: { minReplicas: minReplicas, maxReplicas: 1 }
  }
 }
}
output url string = 'https://${app.properties.configuration.ingress.fqdn}'
