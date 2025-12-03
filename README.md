# Tenant-Wide VM Availability Monitoring Solution

## Overview

This solution monitors VM availability across your entire Azure tenant (all subscriptions) and sends email alerts only for unexpected downtime events. It filters out expected events like user-initiated shutdowns and deallocations.

### Architecture

```
VM Availability Metric Alert (Management Group Scope)
    ↓
Action Group (Webhook)
    ↓
Azure Function (with Managed Identity)
    ↓
Query Azure Resource Graph (checks why VM went down)
    ↓
Filter expected events (deallocations, user-initiated restarts)
    ↓
Send email via Microsoft Graph API (only for unexpected events)
```

### Features
- ✅ Monitors ALL VMs across ALL subscriptions automatically
- ✅ No hardcoded subscription lists
- ✅ Automatically covers new subscriptions and VMs
- ✅ Smart filtering - only alerts on unexpected downtime
- ✅ Estimated cost: ~$2-5/month

---

## Prerequisites

1. Azure CLI installed and authenticated
2. Terraform installed (v1.0+)
3. An Azure AD App Registration for Microsoft Graph API access
4. Permissions to create resources at Management Group scope
5. Owner or Contributor role at Root Management Group level

---

## Step 1: Create Azure AD App Registration for Graph API

This app will be used by the Function to send emails via Microsoft Graph API.

```bash
# Create App Registration
APP_NAME="vm-availability-monitoring-app"
APP_ID=$(az ad app create \
  --display-name "$APP_NAME" \
  --query appId -o tsv)

echo "App ID: $APP_ID"

# Create Service Principal
az ad sp create --id $APP_ID

# Create Client Secret (save this - you'll need it!)
CLIENT_SECRET=$(az ad app credential reset \
  --id $APP_ID \
  --query password -o tsv)

echo "Client Secret: $CLIENT_SECRET"
echo "⚠️  SAVE THIS SECRET - you won't be able to retrieve it again!"

# Get Tenant ID
TENANT_ID=$(az account show --query tenantId -o tsv)
echo "Tenant ID: $TENANT_ID"

# Grant Microsoft Graph API permissions
# Mail.Send permission
az ad app permission add \
  --id $APP_ID \
  --api 00000003-0000-0000-c000-000000000000 \
  --api-permissions e1fe6dd8-ba31-4d61-89e7-88639da4683d=Role

# Grant admin consent (requires Global Administrator)
az ad app permission admin-consent --id $APP_ID

echo "✅ App Registration complete"
echo "Save these values:"
echo "  APP_ID: $APP_ID"
echo "  CLIENT_SECRET: $CLIENT_SECRET"
echo "  TENANT_ID: $TENANT_ID"
```

---

## Step 2: Prepare Terraform Variables

Create a file named `terraform.tfvars`:

```hcl
# terraform.tfvars

# Azure Configuration
resource_group_name     = "rg-tenant-vm-monitoring"
location                = "swedencentral"
management_group_id     = "your-root-management-group-id"  # Get this from: az account management-group list

# App Registration (from Step 1)
tenant_id               = "your-tenant-id"
client_id               = "your-app-id"
client_secret           = "your-client-secret"

# Email Configuration
sender_email            = "alerts@yourdomain.com"  # The mailbox that will send emails
alert_email             = "ops-team@yourdomain.com"  # Where to send alerts

# Tags
tags = {
  Environment = "production"
  ManagedBy   = "terraform"
  Project     = "vm-availability-monitoring"
  Owner       = "your-name"
}
```

---

## Step 3: Terraform Configuration

### `main.tf`

```hcl
terraform {
  required_version = ">= 1.0"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 3.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.0"
    }
  }
}

provider "azurerm" {
  features {}
}

# Data source for current subscription
data "azurerm_client_config" "current" {}

# Resource Group
resource "azurerm_resource_group" "monitoring" {
  name     = var.resource_group_name
  location = var.location
  tags     = var.tags
}

# Storage Account for Function App
resource "azurerm_storage_account" "function" {
  name                     = "stavmmon${random_string.suffix.result}"
  resource_group_name      = azurerm_resource_group.monitoring.name
  location                 = azurerm_resource_group.monitoring.location
  account_tier             = "Standard"
  account_replication_type = "LRS"
  tags                     = var.tags
}

# Random suffix for unique names
resource "random_string" "suffix" {
  length  = 8
  special = false
  upper   = false
}

# App Service Plan for Function App
resource "azurerm_service_plan" "function" {
  name                = "asp-vm-monitoring"
  resource_group_name = azurerm_resource_group.monitoring.name
  location            = azurerm_resource_group.monitoring.location
  os_type             = "Linux"
  sku_name            = "Y1"  # Consumption plan
  tags                = var.tags
}

# Function App
resource "azurerm_linux_function_app" "monitoring" {
  name                       = "func-vmmon-${random_string.suffix.result}"
  resource_group_name        = azurerm_resource_group.monitoring.name
  location                   = azurerm_resource_group.monitoring.location
  service_plan_id            = azurerm_service_plan.function.id
  storage_account_name       = azurerm_storage_account.function.name
  storage_account_access_key = azurerm_storage_account.function.primary_access_key
  tags                       = var.tags

  site_config {
    application_stack {
      python_version = "3.11"
    }
  }

  app_settings = {
    "FUNCTIONS_WORKER_RUNTIME"       = "python"
    "TENANT_ID"                      = var.tenant_id
    "CLIENT_ID"                      = var.client_id
    "CLIENT_SECRET"                  = var.client_secret
    "SENDER_EMAIL"                   = var.sender_email
    "ALERT_EMAIL"                    = var.alert_email
    "APPINSIGHTS_INSTRUMENTATIONKEY" = azurerm_application_insights.monitoring.instrumentation_key
  }

  identity {
    type = "SystemAssigned"
  }
}

# Application Insights
resource "azurerm_application_insights" "monitoring" {
  name                = "appi-vm-monitoring"
  resource_group_name = azurerm_resource_group.monitoring.name
  location            = azurerm_resource_group.monitoring.location
  application_type    = "other"
  tags                = var.tags
}

# Action Group
resource "azurerm_monitor_action_group" "vm_availability" {
  name                = "ag-vm-availability"
  resource_group_name = azurerm_resource_group.monitoring.name
  short_name          = "vmavail"
  tags                = var.tags

  webhook_receiver {
    name                    = "vm-availability-webhook"
    service_uri             = "https://${azurerm_linux_function_app.monitoring.default_hostname}/api/VMAvailabilityChecker"
    use_common_alert_schema = true
  }
}

# Role Assignment - Reader at Management Group level
resource "azurerm_role_assignment" "function_reader" {
  scope                = "/providers/Microsoft.Management/managementGroups/${var.management_group_id}"
  role_definition_name = "Reader"
  principal_id         = azurerm_linux_function_app.monitoring.identity[0].principal_id
}

# Output Function App details
output "function_app_name" {
  value = azurerm_linux_function_app.monitoring.name
}

output "function_app_default_hostname" {
  value = azurerm_linux_function_app.monitoring.default_hostname
}

output "action_group_id" {
  value = azurerm_monitor_action_group.vm_availability.id
}

output "function_principal_id" {
  value = azurerm_linux_function_app.monitoring.identity[0].principal_id
}
```

### `variables.tf`

```hcl
variable "resource_group_name" {
  description = "Name of the resource group"
  type        = string
}

variable "location" {
  description = "Azure region"
  type        = string
}

variable "management_group_id" {
  description = "Management Group ID to monitor (usually root MG)"
  type        = string
}

variable "tenant_id" {
  description = "Azure AD Tenant ID"
  type        = string
}

variable "client_id" {
  description = "App Registration Client ID"
  type        = string
}

variable "client_secret" {
  description = "App Registration Client Secret"
  type        = string
  sensitive   = true
}

variable "sender_email" {
  description = "Email address to send alerts from"
  type        = string
}

variable "alert_email" {
  description = "Email address to send alerts to"
  type        = string
}

variable "tags" {
  description = "Tags to apply to resources"
  type        = map(string)
  default     = {}
}
```

---

## Step 4: Azure Function Code

Create the following directory structure:

```
function-app/
├── VMAvailabilityChecker/
│   ├── __init__.py
│   └── function.json
├── requirements.txt
└── host.json
```

### `function-app/VMAvailabilityChecker/__init__.py`

```python
import azure.functions as func
import json
import logging
from azure.identity import DefaultAzureCredential, ClientSecretCredential
from azure.mgmt.resourcegraph import ResourceGraphClient
from azure.mgmt.resourcegraph.models import QueryRequest
import os
import asyncio

# For Microsoft Graph SDK
from msgraph import GraphServiceClient
from msgraph.generated.users.item.send_mail.send_mail_post_request_body import SendMailPostRequestBody
from msgraph.generated.models.message import Message
from msgraph.generated.models.item_body import ItemBody
from msgraph.generated.models.body_type import BodyType
from msgraph.generated.models.recipient import Recipient
from msgraph.generated.models.email_address import EmailAddress


async def main(req: func.HttpRequest) -> func.HttpResponse:
    logging.info('VM Availability webhook triggered')
    
    try:
        # Parse the alert payload (Common Alert Schema)
        alert_data = req.get_json()
        logging.info(f'Received alert data: {json.dumps(alert_data, indent=2)}')
        
        # Extract VM information from alert
        essentials = alert_data.get('data', {}).get('essentials', {})
        alert_target_ids = essentials.get('alertTargetIDs', [])
        
        if not alert_target_ids:
            logging.error('No target resource IDs found in alert')
            return func.HttpResponse("No target resources", status_code=400)
        
        vm_resource_id = alert_target_ids[0]
        logging.info(f'Processing alert for VM: {vm_resource_id}')
        
        # Extract VM details from resource ID
        vm_parts = vm_resource_id.split('/')
        subscription_id = vm_parts[2]
        resource_group = vm_parts[4]
        vm_name = vm_parts[8]
        
        # Query Resource Graph to check WHY the VM went down
        should_alert, reason_details = check_vm_health_reason(vm_resource_id)
        
        if should_alert:
            # Send email alert
            await send_email_via_graph(
                vm_name=vm_name,
                subscription_id=subscription_id,
                resource_group=resource_group,
                vm_resource_id=vm_resource_id,
                reason_details=reason_details,
                alert_severity=essentials.get('severity', 'Unknown'),
                fired_time=essentials.get('firedDateTime', 'Unknown')
            )
            logging.info(f'Alert email sent for VM: {vm_name}')
            return func.HttpResponse("Alert sent", status_code=200)
        else:
            logging.info(f'Skipping alert for VM {vm_name} - expected event')
            return func.HttpResponse("Expected event - no alert sent", status_code=200)
            
    except Exception as e:
        logging.error(f'Error processing alert: {str(e)}', exc_info=True)
        return func.HttpResponse(f"Error: {str(e)}", status_code=500)


def check_vm_health_reason(vm_resource_id: str) -> tuple[bool, str]:
    """
    Query Azure Resource Graph to determine if this is an expected or unexpected VM event.
    Returns: (should_alert: bool, reason_details: str)
    """
    try:
        # Authenticate using Managed Identity
        credential = DefaultAzureCredential()
        rg_client = ResourceGraphClient(credential)
        
        # Query for recent health annotations for this specific VM
        query = f"""
        healthresources
        | where type == "microsoft.resourcehealth/resourceannotations"
        | where properties.targetResourceId =~ "{vm_resource_id}"
        | where todatetime(properties.occurredTime) > ago(15m)
        | project 
            annotationName = tostring(properties.annotationName),
            reason = tostring(properties.reason),
            context = tostring(properties.context),
            impactType = tostring(properties.impactType),
            occurredTime = todatetime(properties.occurredTime)
        | order by occurredTime desc
        | take 1
        """
        
        logging.info(f'Executing Resource Graph query for VM: {vm_resource_id}')
        request = QueryRequest(query=query)
        response = rg_client.resources(request)
        
        # Check if this is an expected event
        if response.data and len(response.data) > 0:
            event = response.data[0]
            annotation = event.get('annotationName', '')
            context = event.get('context', '')
            reason = event.get('reason', '')
            impact = event.get('impactType', '')
            occurred = event.get('occurredTime', '')
            
            logging.info(f'Found health annotation: {annotation}, context: {context}')
            
            # Define expected events that should NOT trigger alerts
            expected_annotations = [
                'VirtualMachineDeallocationInitiated',
                'VirtualMachineStartInitiatedByControlPlane'
            ]
            
            # If it's a customer-initiated expected event, don't alert
            if annotation in expected_annotations and context == 'Customer Initiated':
                return False, f"Expected event: {annotation} ({context})"
            
            # This is an unexpected event - alert!
            reason_details = f"""
Annotation: {annotation}
Reason: {reason}
Context: {context}
Impact Type: {impact}
Occurred Time: {occurred}
"""
            return True, reason_details
        else:
            # No health annotation found - this might be concerning
            logging.warning(f'No health annotation found for VM: {vm_resource_id}')
            return True, "No health annotation found - possible unexpected failure or metric spike"
    
    except Exception as e:
        logging.error(f'Error querying Resource Graph: {str(e)}', exc_info=True)
        # In case of error, err on the side of alerting
        return True, f"Error checking health status: {str(e)}"


async def send_email_via_graph(vm_name: str, subscription_id: str, resource_group: str, 
                               vm_resource_id: str, reason_details: str, 
                               alert_severity: str, fired_time: str):
    """Send email alert using Microsoft Graph API"""
    
    try:
        # Authenticate with Graph API using App Registration
        credential = ClientSecretCredential(
            tenant_id=os.environ.get('TENANT_ID'),
            client_id=os.environ.get('CLIENT_ID'),
            client_secret=os.environ.get('CLIENT_SECRET')
        )
        
        scopes = ['https://graph.microsoft.com/.default']
        client = GraphServiceClient(credentials=credential, scopes=scopes)
        
        # Determine severity color
        severity_colors = {
            'Sev0': '#d13438',
            'Sev1': '#d13438',
            'Sev2': '#ff8c00',
            'Sev3': '#fcd116',
            'Sev4': '#107c10'
        }
        color = severity_colors.get(alert_severity, '#107c10')
        
        # Create email message
        message = Message()
        message.subject = f"🚨 VM Availability Alert: {vm_name} ({alert_severity})"
        message.body = ItemBody()
        message.body.content_type = BodyType.Html
        message.body.content = f"""
        <html>
        <head>
            <style>
                body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; }}
                .header {{ background-color: {color}; color: white; padding: 20px; border-radius: 5px 5px 0 0; }}
                .content {{ padding: 20px; border: 1px solid #ddd; border-radius: 0 0 5px 5px; }}
                table {{ border-collapse: collapse; width: 100%; margin-top: 15px; }}
                td {{ padding: 10px; border: 1px solid #ddd; }}
                .label {{ font-weight: bold; background-color: #f5f5f5; width: 30%; }}
                .button {{ 
                    background-color: #0078d4; 
                    color: white; 
                    padding: 10px 20px; 
                    text-decoration: none; 
                    border-radius: 3px; 
                    display: inline-block; 
                    margin-top: 15px;
                }}
                pre {{ background-color: #f5f5f5; padding: 10px; border-radius: 3px; }}
            </style>
        </head>
        <body>
            <div class="header">
                <h2>⚠️ VM Availability Issue Detected</h2>
            </div>
            <div class="content">
                <p>An unexpected VM availability issue has been detected:</p>
                
                <table>
                    <tr>
                        <td class="label">VM Name</td>
                        <td>{vm_name}</td>
                    </tr>
                    <tr>
                        <td class="label">Subscription ID</td>
                        <td>{subscription_id}</td>
                    </tr>
                    <tr>
                        <td class="label">Resource Group</td>
                        <td>{resource_group}</td>
                    </tr>
                    <tr>
                        <td class="label">Alert Severity</td>
                        <td>{alert_severity}</td>
                    </tr>
                    <tr>
                        <td class="label">Fired Time</td>
                        <td>{fired_time}</td>
                    </tr>
                    <tr>
                        <td class="label">Event Details</td>
                        <td><pre>{reason_details}</pre></td>
                    </tr>
                </table>
                
                <a href="https://portal.azure.com/#@/resource{vm_resource_id}" class="button">
                    View VM in Azure Portal
                </a>
            </div>
        </body>
        </html>
        """
        
        # Set recipient
        recipient = Recipient()
        recipient.email_address = EmailAddress()
        recipient.email_address.address = os.environ.get('ALERT_EMAIL')
        message.to_recipients = [recipient]
        
        # Send the email
        request_body = SendMailPostRequestBody()
        request_body.message = message
        
        sender_email = os.environ.get('SENDER_EMAIL')
        await client.users.by_user_id(sender_email).send_mail.post(request_body)
        
        logging.info(f'Email successfully sent to {os.environ.get("ALERT_EMAIL")}')
        
    except Exception as e:
        logging.error(f'Error sending email via Graph API: {str(e)}', exc_info=True)
        raise
```

### `function-app/VMAvailabilityChecker/function.json`

```json
{
  "scriptFile": "__init__.py",
  "bindings": [
    {
      "authLevel": "anonymous",
      "type": "httpTrigger",
      "direction": "in",
      "name": "req",
      "methods": ["post"]
    },
    {
      "type": "http",
      "direction": "out",
      "name": "$return"
    }
  ]
}
```

### `function-app/requirements.txt`

```
azure-functions
azure-identity
azure-mgmt-resourcegraph
msgraph-sdk==1.0.0
```

### `function-app/host.json`

```json
{
  "version": "2.0",
  "logging": {
    "applicationInsights": {
      "samplingSettings": {
        "isEnabled": true,
        "maxTelemetryItemsPerSecond": 20
      }
    }
  },
  "extensionBundle": {
    "id": "Microsoft.Azure.Functions.ExtensionBundle",
    "version": "[4.*, 5.0.0)"
  }
}
```

---

## Step 5: Deployment Steps

### 5.1 Deploy Infrastructure with Terraform

```bash
# Initialize Terraform
cd terraform
terraform init

# Review the plan
terraform plan

# Apply the configuration
terraform apply

# Save outputs
terraform output -json > outputs.json
FUNCTION_APP_NAME=$(terraform output -raw function_app_name)
ACTION_GROUP_ID=$(terraform output -raw action_group_id)

echo "Function App Name: $FUNCTION_APP_NAME"
echo "Action Group ID: $ACTION_GROUP_ID"
```

### 5.2 Deploy Function Code

```bash
# Navigate to function directory
cd ../function-app

# Create deployment package
zip -r function.zip . -x "*.git*" -x "*__pycache__*"

# Deploy to Function App
az functionapp deployment source config-zip \
  --resource-group rg-tenant-vm-monitoring \
  --name $FUNCTION_APP_NAME \
  --src function.zip

# Wait for deployment to complete
sleep 30

# Verify function is running
az functionapp function show \
  --resource-group rg-tenant-vm-monitoring \
  --name $FUNCTION_APP_NAME \
  --function-name VMAvailabilityChecker

echo "✅ Function deployed successfully"
```

### 5.3 Create VM Availability Metric Alert

**Option A: Using Azure CLI (Single Subscription)**

```bash
# For a single subscription
SUBSCRIPTION_ID=$(az account show --query id -o tsv)

az monitor metrics alert create \
  --name "VM-Availability-Alert" \
  --resource-group rg-tenant-vm-monitoring \
  --scopes "/subscriptions/$SUBSCRIPTION_ID" \
  --condition "avg VmAvailabilityMetric < 1" \
  --window-size 5m \
  --evaluation-frequency 5m \
  --action $ACTION_GROUP_ID \
  --description "Monitors VM availability and alerts on unexpected downtime" \
  --severity 2
```

**Option B: Using Azure Portal (Management Group Scope) - RECOMMENDED**

Since Azure CLI doesn't fully support Management Group scoped metric alerts, use the Portal:

1. Go to **Azure Monitor** → **Alerts** → **Create** → **Alert rule**
2. **Scope**:
   - Click "Select scope"
   - Switch to "Management Groups" tab
   - Select your Root Management Group
   - Filter resource type: "Virtual machines"
   - Click "Done"
3. **Condition**:
   - Click "Add condition"
   - Signal name: "VM Availability Metric (Preview)"
   - Operator: Less than
   - Aggregation type: Average
   - Threshold value: 1
   - Evaluation frequency: 5 minutes
   - Click "Done"
4. **Actions**:
   - Click "Select action groups"
   - Select "ag-vm-availability" (created by Terraform)
   - Click "Select"
5. **Details**:
   - Severity: 2 - Warning
   - Alert rule name: "VM-Availability-Tenant-Wide"
   - Description: "Monitors VM availability across entire tenant"
   - Resource group: rg-tenant-vm-monitoring
6. **Review + create** → **Create**

**Option C: Using Azure Policy (Auto-deploy per subscription)**

If Management Group scope doesn't work, deploy using Azure Policy. See `azure-policy.json` below.

---

## Step 6: Testing the Solution

### 6.1 Test the Function Manually

```bash
# Get function URL
FUNCTION_URL=$(az functionapp function show \
  --resource-group rg-tenant-vm-monitoring \
  --name $FUNCTION_APP_NAME \
  --function-name VMAvailabilityChecker \
  --query invokeUrlTemplate -o tsv)

# Test with sample alert payload
curl -X POST $FUNCTION_URL \
  -H "Content-Type: application/json" \
  -d '{
    "data": {
      "essentials": {
        "alertTargetIDs": [
          "/subscriptions/YOUR_SUB_ID/resourceGroups/YOUR_RG/providers/Microsoft.Compute/virtualMachines/YOUR_VM"
        ],
        "severity": "Sev2",
        "firedDateTime": "2025-10-21T12:00:00Z"
      }
    }
  }'
```

### 6.2 Test with Real VM

```bash
# Stop a test VM to trigger alert
az vm deallocate \
  --resource-group your-test-rg \
  --name your-test-vm

# Wait 5-10 minutes for alert to fire

# Check Function App logs
az monitor app-insights query \
  --app $FUNCTION_APP_NAME \
  --analytics-query "traces | order by timestamp desc | take 50"
```

---

## Step 7: Monitoring and Troubleshooting

### View Function Logs

```bash
# Stream live logs
az webapp log tail \
  --resource-group rg-tenant-vm-monitoring \
  --name $FUNCTION_APP_NAME

# Or use Application Insights in Azure Portal
```

### Check Alert Rules

```bash
# List all alerts
az monitor metrics alert list \
  --resource-group rg-tenant-vm-monitoring

# Check alert status
az monitor metrics alert show \
  --name VM-Availability-Alert \
  --resource-group rg-tenant-vm-monitoring
```

### Common Issues

1. **No emails received**:
   - Check Graph API permissions are granted and admin consent given
   - Verify `SENDER_EMAIL` has permission to send mail
   - Check Function App logs for errors

2. **Function not triggered**:
   - Verify Action Group webhook URL is correct
   - Check webhook is using "Common Alert Schema"
   - Test function manually with curl

3. **"No health annotation found" in emails**:
   - This is normal for some events - Resource Graph may not have annotation yet
   - Consider adding delay or retry logic

---

## Step 8: Cost Optimization

### Expected Costs

- **Function App (Consumption)**: ~$0.40/month (assuming 2000 executions)
- **Storage Account**: ~$0.05/month
- **Application Insights**: ~$2/month
- **Metric Alert Rules**: ~$0.10/rule/month
- **Action Group**: Free
- **Total**: ~$2-5/month

### Optimization Tips

1. Adjust evaluation frequency (5min vs 15min)
2. Use Basic tier Application Insights
3. Reduce log retention period

---

## Appendix A: Azure Policy (Alternative Deployment Method)

If Management Group scoped alerts don't work, use this policy to auto-deploy alerts per subscription.

### `azure-policy.json`

```json
{
  "properties": {
    "displayName": "Deploy VM Availability Alert",
    "policyType": "Custom",
    "mode": "All",
    "description": "Automatically deploys VM availability metric alerts to all subscriptions",
    "metadata": {
      "category": "Monitoring"
    },
    "parameters": {
      "actionGroupId": {
        "type": "String",
        "metadata": {
          "displayName": "Action Group Resource ID",
          "description": "Resource ID of the Action Group to trigger"
        }
      }
    },
    "policyRule": {
      "if": {
        "allOf": [
          {
            "field": "type",
            "equals": "Microsoft.Compute/virtualMachines"
          }
        ]
      },
      "then": {
        "effect": "deployIfNotExists",
        "details": {
          "type": "Microsoft.Insights/metricAlerts",
          "name": "[concat(field('name'), '-availability-alert')]",
          "roleDefinitionIds": [
            "/providers/Microsoft.Authorization/roleDefinitions/b24988ac-6180-42a0-ab88-20f7382dd24c"
          ],
          "deployment": {
            "properties": {
              "mode": "incremental",
              "template": {
                "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
                "contentVersion": "1.0.0.0",
                "parameters": {
                  "vmName": {
                    "type": "string"
                  },
                  "vmId": {
                    "type": "string"
                  },
                  "actionGroupId": {
                    "type": "string"
                  }
                },
                "resources": [
                  {
                    "type": "Microsoft.Insights/metricAlerts",
                    "apiVersion": "2018-03-01",
                    "name": "[concat(parameters('vmName'), '-availability-alert')]",
                    "location": "global",
                    "properties": {
                      "description": "Alert when VM availability drops below 1",
                      "severity": 2,
                      "enabled": true,
                      "scopes": [
                        "[parameters('vmId')]"
                      ],
                      "evaluationFrequency": "PT5M",
                      "windowSize": "PT5M",
                      "criteria": {
                        "allOf": [
                          {
                            "threshold": 1,
                            "name": "Metric1",
                            "metricNamespace": "Microsoft.Compute/virtualMachines",
                            "metricName": "VmAvailabilityMetric",
                            "operator": "LessThan",
                            "timeAggregation": "Average",
                            "criterionType": "StaticThresholdCriterion"
                          }
                        ],
                        "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria"
                      },
                      "actions": [
                        {
                          "actionGroupId": "[parameters('actionGroupId')]"
                        }
                      ]
                    }
                  }
                ]
              },
              "parameters": {
                "vmName": {
                  "value": "[field('name')]"
                },
                "vmId": {
                  "value": "[field('id')]"
                },
                "actionGroupId": {
                  "value": "[parameters('actionGroupId')]"
                }
              }
            }
          }
        }
      }
    }
  }
}
```

---

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.