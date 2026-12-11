'''
Service functions to support registering a workflow with a platform
'''
import gzip
import json
import uuid

import boto3
from botocore.config import Config

from core.config import get_settings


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


def post_workflow_to_lambda(
    *,
    workflow_version_id: uuid.UUID,
    workflow_id: uuid.UUID,
    project_id: str,
    name: str,
    version_number: int,
    body: bytes,
    content_hash: str,
    tags: dict[str, str],
    first_engine_workflow_id: str | None = None,
) -> str | None:
    '''
    Register one workflow version with the execution engine, through the Lambda.

    `body` is the gzip-compressed definition. The first version of a workflow is
    registered as a new engine workflow. Later versions pass the first version's
    engine id as `first_engine_workflow_id`, and are registered as new versions of it.

    Returns the engine workflow id, or None if no Lambda is configured.
    '''
    lambda_fn = get_settings().LAMBDA_WORKFLOW_ARN
    if lambda_fn is None:
        return None
    lambda_read_timeout = get_settings().LAMBDA_WORKFLOW_READ_TIMEOUT

    payload = {
        "source": "ngs360",
        "tags": {
            **tags,
            "ngs360_env": get_settings().ENVIRONMENT,
            "ngs360_project_id": project_id,
        },
        "body": gzip.decompress(body).decode("utf-8"),
        "content_hash": content_hash,
        "id": str(workflow_id),
        "workflow_version_id": str(workflow_version_id),
        "version_number": version_number,
    }

    if first_engine_workflow_id is None:
        payload["action"] = "create_workflow"
        payload["name"] = name
    else:
        payload["action"] = "create_workflow_version"
        payload["external_workflow_id"] = first_engine_workflow_id

    response = _invoke_lambda(lambda_fn, payload, lambda_read_timeout)
    return response['arn']
