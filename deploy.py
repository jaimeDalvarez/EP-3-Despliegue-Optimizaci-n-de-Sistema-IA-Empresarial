import os
import shutil
import tarfile
import boto3
import tensorflow as tf
from sagemaker.core import image_uris
from sagemaker.core.helper.session_helper import Session
from sagemaker.serve import ModelBuilder

region = "us-east-1"
role = "arn:aws:iam::472961221505:role/LabRole"
boto_session = boto3.Session(region_name=region)
session = Session(boto_session=boto_session)
bucket = session.default_bucket()

artifacts_dir = "artifacts"
os.makedirs(os.path.join(artifacts_dir, "code"), exist_ok=True)
shutil.copy("inference.py", os.path.join(artifacts_dir, "code", "inference.py"))

tar_path = "model.tar.gz"
with tarfile.open(tar_path, "w:gz") as tar:
    tar.add(artifacts_dir, arcname=".")

s3_key = "shopfast/model/model.tar.gz"
boto_session.client("s3").upload_file(tar_path, bucket, s3_key)
model_s3_uri = f"s3://{bucket}/{s3_key}"
print("Archivo generado y subido a:", model_s3_uri)

supported_versions = {"2.14", "2.16", "2.18", "2.19", "2.20"}
tf_major_minor = ".".join(tf.__version__.split(".")[:2])
tf_version = tf_major_minor if tf_major_minor in supported_versions else "2.16"

tf_image_uri = image_uris.retrieve(
    framework="tensorflow",
    region=region,
    version=tf_version,
    instance_type="ml.m5.large",
    image_scope="inference",
)

model_builder = ModelBuilder(
    model_path=model_s3_uri,
    image_uri=tf_image_uri,
    role_arn=role,
    sagemaker_session=session,
)

model = model_builder.build(model_name="shopfast-tf-model")
endpoint = model_builder.deploy(
    endpoint_name="shopfast-endpoint",
    instance_type="ml.m5.large",
    initial_instance_count=1,
)
print("Endpoint desplegado:", endpoint)