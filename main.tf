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