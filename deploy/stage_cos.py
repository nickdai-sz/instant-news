"""Copy a verified image through Tencent COS and let the server import it."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

from qcloud_cos import CosConfig, CosS3Client


def required(name: str, pattern: str = r"\S+") -> str:
    value = os.environ.get(name, "").strip()
    if not re.fullmatch(pattern, value):
        raise SystemExit(f"缺少或无效的部署配置 {name}")
    return value


def main() -> None:
    archive_path, ssh_config, host, release = sys.argv[1:]
    archive = Path(archive_path)
    size = archive.stat().st_size
    if not 0 < size <= 5 * 1024**3:
        raise SystemExit("镜像归档必须小于或等于 COS 简单复制的 5 GiB 上限")

    revision = required("GITHUB_SHA", r"[a-f0-9]{40}")
    run = required("GITHUB_RUN_ID", r"\d+")
    attempt = required("GITHUB_RUN_ATTEMPT", r"\d+")
    key = f"trendradar/releases/{revision}/{run}-{attempt}/image.tar.gz"
    bucket_name = r"[a-z0-9-]+-\d+"
    source_bucket = required("COS_HONG_KONG_BUCKET", bucket_name)
    target_bucket = required("COS_SHANGHAI_BUCKET", bucket_name)

    credentials = dict(
        SecretId=required("TENCENT_SECRET_ID"), SecretKey=required("TENCENT_SECRET_KEY"),
        Scheme="https", Timeout=600,
    )
    source_region = "ap-hongkong"
    source = CosS3Client(CosConfig(Region=source_region, **credentials))
    target = CosS3Client(CosConfig(Region="ap-shanghai", **credentials))

    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    print(f"上传 {size / 1024**2:.0f} MiB 到香港 COS", flush=True)
    source.upload_file(
        Bucket=source_bucket, Key=key, LocalFilePath=str(archive), PartSize=16,
        MAXThread=8, EnableMD5=True, ACL="private",
    )
    print("请求 COS 服务端复制到上海", flush=True)
    target.copy_object(
        Bucket=target_bucket, Key=key, ACL="private",
        CopySource={"Bucket": source_bucket, "Key": key, "Region": source_region},
    )
    if int(target.head_object(Bucket=target_bucket, Key=key)["Content-Length"]) != size:
        raise SystemExit("上海 COS 对象大小与本地归档不一致")

    print("上海服务器下载并验证镜像", flush=True)
    url = target.get_presigned_url(Method="GET", Bucket=target_bucket, Key=key, Expired=1800)
    subprocess.run(
        ["ssh", "-F", ssh_config, host, f"bash {release}/load-image.sh"],
        input=f"{digest}\n{url}\n", text=True, check=True,
    )
    target.delete_object(Bucket=target_bucket, Key=key)
    source.delete_object(Bucket=source_bucket, Key=key)
    print("镜像已导入，已删除本次香港和上海中转对象", flush=True)


if __name__ == "__main__":
    main()
