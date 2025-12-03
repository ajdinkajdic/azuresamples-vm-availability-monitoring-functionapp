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