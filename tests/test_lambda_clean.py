import copy
import os
from unittest.mock import patch

import pytest

from . import conftest
from . import common

from calcloud import io
from calcloud import s3

import clean_handler


def assert_all_artifacts(comm, datasets):
    """checks that all inputs/outputs/messages (ingested only) and control files exit only for the list of datasets provided"""
    # control
    xdata = comm.xdata.listl()
    assert sorted(xdata) == sorted(datasets)

    # messages
    expected_messages = [f"ingested-{dataset}" for dataset in datasets]
    actual_messages = comm.messages.listl()
    assert sorted(actual_messages) == sorted(expected_messages)

    # inputs
    expected_inputs = [f"{dataset}.tar.gz" for dataset in datasets]
    actual_inputs = comm.inputs.listl()
    assert sorted(actual_inputs) == sorted(expected_inputs)

    # outputs
    actual_outputs = comm.outputs.listl()
    expected_outputs = []
    for dataset in datasets:
        expected_outputs.append(f"{dataset}/{dataset}.tar.gz")
        expected_outputs.append(f"{dataset}/{dataset}.txt")
    assert sorted(actual_outputs) == sorted(expected_outputs)


def test_clean_all_empty(s3_client):
    """tests clean-all on an otherwise empty messages directory"""
    # ensure we have an empty messages directory
    comm = io.get_io_bundle()
    common.assert_empty_messages(comm)

    # place a clean-all message
    comm.messages.put("clean-all")
    mess = comm.messages.listl()
    assert "clean-all" in mess

    # clean-all should be safe when there are no datasets to clean
    all_event = conftest.get_message_event("clean-all")
    clean_handler.lambda_handler(all_event, {})
    common.assert_empty_messages(comm)
    assert comm.list_s3() == []


def test_clean_all_datasets(s3_client):
    """clean-all removes dataset artifacts directly without creating broadcast messages."""

    # ensure we have an empty messages directory
    comm = io.get_io_bundle()
    
    # Add datasets to the messages S3 folder
    datasets, _ = common.setup_diverse_messages(comm)
    
    for dataset in datasets:
        # Add files to the inputs, outputs, and control S3 folders
        comm.inputs.put(f"{dataset}.tar.gz")
        comm.outputs.put(f"{dataset}/output.txt")
        comm.control.put(f"{dataset}/env")
        
        # Add a job.json file to the control S3 folder for each dataset
        comm.xdata.put(dataset, io.get_default_metadata())

    # insert the clean-all
    comm.messages.put("clean-all")

    # run the lambda
    all_event = conftest.get_message_event("clean-all")
    with patch.object(comm.client, "put_object", wraps=comm.client.put_object) as put_object:
        clean_handler.lambda_handler(all_event, {})

    assert comm.list_s3() == []
    put_object.assert_not_called()


def test_clean_all_uses_exact_prefixes_and_removes_unrecognized_messages(s3_client):
    comm = io.get_io_bundle()
    bucket = conftest.BUCKET
    target_keys = [
        "inputs/example.tar.gz",
        "outputs/example/result.txt",
        "control/example/job.json",
        "messages/unrecognized-message",
        "messages/nested/unknown",
    ]
    other_keys = ["inputs-backup/example.tar.gz", "outputs-old/result.txt", "control-backup/job.json", "other/file"]
    for key in target_keys + other_keys:
        s3_client.put_object(Bucket=bucket, Key=key, Body=b"")
    comm.messages.put("clean-all")

    clean_handler.lambda_handler(conftest.get_message_event("clean-all"), {})

    remaining = {obj["Key"] for obj in s3_client.list_objects_v2(Bucket=bucket).get("Contents", [])}
    assert remaining == set(other_keys)


def test_clean_all_deletes_multiple_pages(s3_client):
    comm = io.get_io_bundle()
    bucket = conftest.BUCKET
    for i in range(1001):
        s3_client.put_object(Bucket=bucket, Key=f"messages/unknown-{i:04d}", Body=b"")
    comm.messages.put("clean-all")

    clean_handler.lambda_handler(conftest.get_message_event("clean-all"), {})

    assert s3_client.list_objects_v2(Bucket=bucket, Prefix="messages/").get("KeyCount") == 0


def test_clean_ingested_empty(s3_client):
    """tests clean-ingested with an otherwise empty messages directory"""
    # ensure we have an empty messages directory
    comm = io.get_io_bundle()
    common.assert_empty_messages(comm)

    # place a clean-ingested message
    comm.messages.put("clean-ingested")
    mess = comm.messages.listl()
    assert "clean-ingested" in mess

    # no ingested datasets is a successful no-op
    all_event = conftest.get_message_event("clean-ingested")
    clean_handler.lambda_handler(all_event, {})
    common.assert_empty_messages(comm)


def test_clean_ingested_datasets(s3_client):
    """Only ingested datasets are cleaned, without producing further messages."""
    comm = io.get_io_bundle()
    bucket = conftest.BUCKET
    ingested_datasets = ["ipppssoo1", "wfc3_cau_0c", "skycell-p0797x14y06"]
    other_dataset = "ipppssoo2"
    files_that_should_be_deleted = []
    for dataset in ingested_datasets:
        files_that_should_be_deleted.extend(
            [
                f"inputs/{dataset}.tar.gz",
                f"outputs/{dataset}/output.txt",
                f"control/{dataset}/job.json",
                f"messages/ingested-{dataset}",
                f"messages/processed-{dataset}.trigger",
                f"messages/clouderror-{dataset}.trigger_wait",
            ]
        )
    files_that_should_be_kept = [
        f"inputs/{other_dataset}.tar.gz",
        f"outputs/{other_dataset}/output.txt",
        f"control/{other_dataset}/job.json",
        f"messages/processed-{other_dataset}.trigger",
        "inputs/ipppssoo1-extra.tar.gz",
        "outputs/ipppssoo1-extra/output.txt",
        "control/ipppssoo1-extra/job.json",
        "messages/processed-ipppssoo1-extra.trigger",
        "messages/unrecognized-ipppssoo1",
    ]
    for key in files_that_should_be_deleted + files_that_should_be_kept:
        s3_client.put_object(Bucket=bucket, Key=key, Body=b"")
    comm.messages.put("clean-ingested")

    with patch.object(comm.client, "put_object", wraps=comm.client.put_object) as put_object:
        clean_handler.lambda_handler(conftest.get_message_event("clean-ingested"), {})

    remaining = {obj["Key"] for obj in s3_client.list_objects_v2(Bucket=bucket).get("Contents", [])}
    assert remaining == set(files_that_should_be_kept)
    put_object.assert_not_called()


def test_clean_ingested_deletes_multiple_pages(s3_client):
    comm = io.get_io_bundle()
    bucket = conftest.BUCKET
    for i in range(1001):
        s3_client.put_object(Bucket=bucket, Key=f"outputs/ipppssoo1/{i:04d}", Body=b"")
    comm.messages.put("ingested-ipppssoo1")
    comm.messages.put("clean-ingested")

    clean_handler.lambda_handler(conftest.get_message_event("clean-ingested"), {})

    assert s3_client.list_objects_v2(Bucket=bucket).get("KeyCount") == 0


def test_clean_ingested_preserves_marker_if_deletion_fails(s3_client):
    comm = io.get_io_bundle()
    comm.inputs.put("ipppssoo1.tar.gz")
    comm.messages.put("ingested-ipppssoo1")
    comm.messages.put("clean-ingested")
    error = {"Errors": [{"Key": "inputs/ipppssoo1.tar.gz", "Code": "AccessDenied"}]}

    with patch.object(comm.client, "delete_objects", return_value=error):
        with pytest.raises(RuntimeError, match="AccessDenied"):
            clean_handler.lambda_handler(conftest.get_message_event("clean-ingested"), {})

    assert "ingested-ipppssoo1" in comm.messages.listl("ingested")
    clean_handler.lambda_handler(conftest.get_message_event("clean-ingested"), {})
    assert comm.list_s3() == []


@pytest.mark.parametrize("include_valid", [False, True])
def test_clean_ingested_skips_malformed_marker(s3_client, caplog, include_valid):
    comm = io.get_io_bundle()
    invalid = "xyz_abc_12"
    files_that_should_be_kept = [
        f"messages/ingested-{invalid}",
        f"inputs/{invalid}.tar.gz",
        f"outputs/{invalid}/output.txt",
        f"control/{invalid}/job.json",
        f"messages/processed-{invalid}",
        "messages/ingested-skycell-p0797x14y06.extra",
        "inputs/skycell-p0797x14y06.tar.gz",
    ]
    files_that_should_be_deleted = [
        "messages/ingested-ipppssoo1",
        "inputs/ipppssoo1.tar.gz",
        "outputs/ipppssoo1/output.txt",
        "control/ipppssoo1/job.json",
    ]
    for key in files_that_should_be_kept + (files_that_should_be_deleted if include_valid else []):
        s3_client.put_object(Bucket=conftest.BUCKET, Key=key, Body=b"")
    comm.messages.put("clean-ingested")

    clean_handler.lambda_handler(conftest.get_message_event("clean-ingested"), {})

    remaining = {obj["Key"] for obj in s3_client.list_objects_v2(Bucket=conftest.BUCKET).get("Contents", [])}
    assert remaining == set(files_that_should_be_kept)
    assert "Skipping invalid ingested dataset names" in caplog.text
    assert invalid in caplog.text
    assert "skycell-p0797x14y06.extra" in caplog.text


def test_clean_single_dataset(s3_client):
    """in the end, via broadcasting each dataset to be cleaned must reach this test case individually"""

    comm = io.get_io_bundle()

    # place control, inputs, outputs, and messages objects for each dataset
    datasets = ["ipppssoo1", "ipppssoo2"]

    # setup the artifacts that need to be cleaned
    d = io.get_default_metadata()
    for i, dataset in enumerate(datasets):
        # control metadata object
        d["job_id"] = i
        comm.xdata.put(dataset, d)

        # empty inputs/outputs
        inputs_s3_path = f"s3://{os.environ['BUCKET']}/inputs/{dataset}.tar.gz"
        outputs_s3_tar = f"s3://{os.environ['BUCKET']}/outputs/{dataset}/{dataset}.tar.gz"
        outputs_s3_log = f"s3://{os.environ['BUCKET']}/outputs/{dataset}/{dataset}.txt"
        s = ""

        s3.put_object(s, inputs_s3_path, client=s3_client)
        s3.put_object(s, outputs_s3_tar, client=s3_client)
        s3.put_object(s, outputs_s3_log, client=s3_client)

        # messages
        comm.messages.put(f"ingested-{dataset}")

    # make sure the setup was all successful
    assert_all_artifacts(comm, datasets)
    # this list will be used in assert_all_artifacts
    assertion_datasets = copy.copy(datasets)
    # run the lambda on each dataset, verifying the state of the bucket after each call
    for dataset in datasets:
        dataset_event = conftest.get_message_event(f"clean-{dataset}")
        clean_handler.lambda_handler(dataset_event, {})
        assertion_datasets.remove(dataset)
        assert_all_artifacts(comm, assertion_datasets)
