// Reference deployment: Azure Container Apps + Cosmos DB (vector + full-text) + Key Vault + Azure OpenAI,
// private-endpoint posture, Entra ID (managed identity) everywhere, Log Analytics / Application Insights.
// NOT yet validated against a live subscription - review SKUs, quotas, API versions and policies before use.
targetScope = 'resourceGroup'

@description('Short lowercase prefix for resource names.')
@minLength(3)
@maxLength(12)
param namePrefix string = 'medtechcp'
param location string = resourceGroup().location
@description('Container image for the control plane API (push yours to ACR; default is a placeholder).')
param containerImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
@description('Lock data services behind private endpoints (recommended).')
param enablePrivateEndpoints bool = true
@description('Deploy an Azure OpenAI / Foundry account with a model deployment.')
param deployAzureOpenAI bool = true
param openAiModelName string = 'gpt-4o-mini'
param openAiModelVersion string = '2024-07-18'
param openAiCapacity int = 10
@description('Optional second Cosmos DB account with the Gremlin API for property-graph traversals.')
param deployGremlinAccount bool = false
@secure()
param bindingSecret string = newGuid()

var suffix = uniqueString(resourceGroup().id)
var cosmosName = toLower('${namePrefix}cos${suffix}')
var kvName = toLower('${namePrefix}kv${take(suffix, 8)}')
var openAiName = toLower('${namePrefix}oai${suffix}')
var embedDim = 256

// ---------------------------------------------------------------- observability
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${namePrefix}-law'
  location: location
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: 90 }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${namePrefix}-appi'
  location: location
  kind: 'web'
  properties: { Application_Type: 'web', WorkspaceResourceId: law.id }
}

// ---------------------------------------------------------------- identity + network
resource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${namePrefix}-id'
  location: location
}

resource vnet 'Microsoft.Network/virtualNetworks@2023-09-01' = {
  name: '${namePrefix}-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.40.0.0/16'] }
    subnets: [
      { name: 'aca', properties: { addressPrefix: '10.40.0.0/23' } }
      { name: 'private-endpoints', properties: { addressPrefix: '10.40.4.0/24' } }
    ]
  }
}

// ---------------------------------------------------------------- Cosmos DB (NoSQL, vector + full-text hybrid search)
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: cosmosName
  location: location
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [{ locationName: location, failoverPriority: 0, isZoneRedundant: false }]
    consistencyPolicy: { defaultConsistencyLevel: 'Session' }
    capabilities: [{ name: 'EnableNoSQLVectorSearch' }, { name: 'EnableNoSQLFullTextSearch' }]
    disableLocalAuth: true                       // Entra ID only
    publicNetworkAccess: enablePrivateEndpoints ? 'Disabled' : 'Enabled'
    backupPolicy: { type: 'Continuous', continuousModeProperties: { tier: 'Continuous7Days' } }
  }
}

resource cosmosDb 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmos
  name: 'medtech_cp'
  properties: { resource: { id: 'medtech_cp' } }
}

resource graphContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDb
  name: 'graph'
  properties: {
    resource: {
      id: 'graph'
      partitionKey: { paths: ['/partition_key'], kind: 'Hash', version: 2 }   // global_* and tenant_<id>_private
      indexingPolicy: {
        indexingMode: 'consistent'
        automatic: true
        includedPaths: [{ path: '/*' }]
        excludedPaths: [{ path: '/embedding/*' }, { path: '/"_etag"/?' }]
        vectorIndexes: [{ path: '/embedding', type: 'diskANN' }]
        fullTextIndexes: [{ path: '/text' }]
      }
      vectorEmbeddingPolicy: {
        vectorEmbeddings: [{ path: '/embedding', dataType: 'float32', distanceFunction: 'cosine', dimensions: embedDim }]
      }
      fullTextPolicy: { defaultLanguage: 'en-US', fullTextPaths: [{ path: '/text', language: 'en-US' }] }
    }
  }
}

resource cosmosGremlin 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = if (deployGremlinAccount) {
  name: '${cosmosName}g'
  location: location
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [{ locationName: location, failoverPriority: 0 }]
    capabilities: [{ name: 'EnableGremlin' }]
    publicNetworkAccess: enablePrivateEndpoints ? 'Disabled' : 'Enabled'
  }
}

// Built-in "Cosmos DB Built-in Data Contributor" role for the app identity
resource cosmosRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, uami.id, 'data-contributor')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    principalId: uami.properties.principalId
    scope: cosmos.id
  }
}

// ---------------------------------------------------------------- Key Vault
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: kvName
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    enablePurgeProtection: true
    publicNetworkAccess: enablePrivateEndpoints ? 'Disabled' : 'Enabled'
  }
}

resource bindingSecretKv 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'binding-secret'
  properties: { value: bindingSecret }
}

resource kvSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: kv
  name: guid(kv.id, uami.id, 'kv-secrets-user')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408f-b874-0f2c9a4ce6c0')
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ---------------------------------------------------------------- Azure OpenAI / Microsoft Foundry (ZDR posture: no stored prompts, Entra ID only)
resource openai 'Microsoft.CognitiveServices/accounts@2024-10-01' = if (deployAzureOpenAI) {
  name: openAiName
  location: location
  kind: 'OpenAI'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: openAiName
    disableLocalAuth: true
    publicNetworkAccess: enablePrivateEndpoints ? 'Disabled' : 'Enabled'
  }
}

resource openaiDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (deployAzureOpenAI) {
  parent: openai
  name: openAiModelName
  sku: { name: 'GlobalStandard', capacity: openAiCapacity }
  properties: { model: { format: 'OpenAI', name: openAiModelName, version: openAiModelVersion } }
}

resource openaiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployAzureOpenAI) {
  scope: openai
  name: guid(openAiName, uami.id, 'openai-user')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ---------------------------------------------------------------- private endpoints + DNS
var privateLinks = [
  { key: 'cosmos', zone: 'privatelink.documents.azure.com', groupId: 'Sql', targetId: cosmos.id, enabled: enablePrivateEndpoints }
  { key: 'kv', zone: 'privatelink.vaultcore.azure.net', groupId: 'vault', targetId: kv.id, enabled: enablePrivateEndpoints }
  { key: 'openai', zone: 'privatelink.openai.azure.com', groupId: 'account', targetId: deployAzureOpenAI ? openai.id : '', enabled: enablePrivateEndpoints && deployAzureOpenAI }
]

resource zones 'Microsoft.Network/privateDnsZones@2020-06-01' = [for l in privateLinks: if (l.enabled) {
  name: l.zone
  location: 'global'
}]

resource zoneLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = [for (l, i) in privateLinks: if (l.enabled) {
  parent: zones[i]
  name: '${l.key}-link'
  location: 'global'
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}]

resource endpoints 'Microsoft.Network/privateEndpoints@2023-09-01' = [for l in privateLinks: if (l.enabled) {
  name: '${namePrefix}-pe-${l.key}'
  location: location
  properties: {
    subnet: { id: '${vnet.id}/subnets/private-endpoints' }
    privateLinkServiceConnections: [{ name: l.key, properties: { privateLinkServiceId: l.targetId, groupIds: [l.groupId] } }]
  }
}]

resource zoneGroups 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-09-01' = [for (l, i) in privateLinks: if (l.enabled) {
  parent: endpoints[i]
  name: 'default'
  properties: { privateDnsZoneConfigs: [{ name: l.key, properties: { privateDnsZoneId: zones[i].id } }] }
}]

// ---------------------------------------------------------------- Container Apps
resource acaEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${namePrefix}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: { customerId: law.properties.customerId, sharedKey: law.listKeys().primarySharedKey }
    }
    vnetConfiguration: { infrastructureSubnetId: '${vnet.id}/subnets/aca', internal: false }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${namePrefix}-api'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${uami.id}': {} } }
  properties: {
    managedEnvironmentId: acaEnv.id
    configuration: {
      ingress: { external: true, targetPort: 8000, transport: 'auto' }
      secrets: [
        { name: 'binding-secret', keyVaultUrl: bindingSecretKv.properties.secretUri, identity: uami.id }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: containerImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'AZURE_CLIENT_ID', value: uami.properties.clientId }
            { name: 'LLM_PROVIDER', value: deployAzureOpenAI ? 'azure_openai' : 'mock' }
            { name: 'AZURE_OPENAI_ENDPOINT', value: deployAzureOpenAI ? openai.properties.endpoint : '' }
            { name: 'AZURE_OPENAI_DEPLOYMENT', value: openAiModelName }
            { name: 'GRAPH_BACKEND', value: 'cosmos' }
            { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
            { name: 'COSMOS_DATABASE', value: 'medtech_cp' }
            { name: 'COSMOS_CONTAINER', value: 'graph' }
            { name: 'BINDING_SECRET', secretRef: 'binding-secret' }
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
          ]
          probes: [{ type: 'Liveness', httpGet: { path: '/health', port: 8000 } }]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 5, rules: [{ name: 'http', http: { metadata: { concurrentRequests: '50' } } }] }
    }
  }
  dependsOn: [kvSecretsUser, cosmosRole]
}

output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
output cosmosEndpoint string = cosmos.properties.documentEndpoint
output keyVaultName string = kv.name
