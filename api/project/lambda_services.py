'''
Service functions to support registering a workflow with a platform
'''
import json
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from core.config import get_settings
from api.project.models import WorkflowVersion


def _invoke_lambda(lambda_fn: str, payload: dict, read_timeout: int) -> dict:
    ''' Invoke lambda fn with payload and return response body '''
    lambda_client = boto3.client(
        "lambda",
        region_name=get_settings().AWS_REGION,
        config=Config(
            connect_timeout=10,
            read_timeout=read_timeout,
            retries={"max_attempts": 1, "mode": "standard"},
        )
    )

    response = lambda_client.invoke(
        FunctionName=lambda_fn,
        InvocationType="RequestResponse",
        Payload=json.dumps(payload),
    )

    body = json.loads(response["Payload"].read().decode("utf-8"))
    return body


def post_workflow_to_lambda(workflow: WorkflowVersion) -> str | None:
    '''
    This method posts the workflow to the lambda fn,
    which is then responsible for registering the workflow on the supported execution engine.
    The lambda fn returns an execution engine workflow id or None
    '''
    lambda_fn = get_settings().LAMBDA_WORKFLOW_ARN
    if lambda_fn is None:
        return None
    lambda_read_timeout = get_settings().LAMBDA_WORKFLOW_READ_TIMEOUT

    # Construct lambda package
    tags = {tag.key: tag.value for tag in (workflow.attributes or [])}

    payload = {
        "source": "ngs360",
        "action": "create_workflow",
        "name": workflow.workflow.name,
        "body": workflow.body,
        "id": str(workflow.workflow.id),
        "tags": tags,
        "content_hash": workflow.content_hash,
        tags["ngs360_env"]: get_settings().ENVIRONMENT
    }

    response = _invoke_lambda(lambda_fn, payload, lambda_read_timeout)
    return response['arn']
