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