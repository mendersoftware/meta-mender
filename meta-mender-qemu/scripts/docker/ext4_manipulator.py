# Copyright 2021 Northern.tech AS
#
#    Licensed under the Apache License, Version 2.0 (the "License");
#    you may not use this file except in compliance with the License.
#    You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS,
#    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#    See the License for the specific language governing permissions and
#    limitations under the License.

import os
import subprocess
from pathlib import PurePath


def get(remote_path, local_path, img: str, partition: int = 2):
    subprocess.check_call(
        [
            "debugfs",
            "-R",
            f"dump -p {remote_path} {local_path}",
            f"{img}?offset={_get_offset(img, partition)}",
        ],
        stderr=subprocess.STDOUT,
    )


EXT4_PUT = 0
EXT4_SYMLINK = 1


def _put_common(
    operation, local_path, remote_path, img, remote_path_mkdir_p=False, partition=2
):
    proc = subprocess.Popen(
        ["debugfs", "-w", f"{img}?offset={_get_offset(img, partition=partition)}"],
        stdin=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if remote_path_mkdir_p:
        # Create parent directories sequencially, to simulate a "mkdir -p" on the final dir
        parent_dirs = list(PurePath(remote_path).parents)[::-1][1:]
        for parent in parent_dirs:
            proc.stdin.write(("mkdir %s\n" % parent).encode())
    proc.stdin.write(("cd %s\n" % os.path.dirname(remote_path)).encode())
    proc.stdin.write(("rm %s\n" % os.path.basename(remote_path)).encode())
    if operation == EXT4_PUT:
        proc.stdin.write(("write %s %s\n" % (local_path, os.path.basename(remote_path))).encode())
    elif operation == EXT4_SYMLINK:
        proc.stdin.write(("symlink %s %s\n" % (os.path.basename(remote_path), local_path)).encode())
    else:
        assert False, "_put_common: Invalid operation"
    proc.stdin.close()
    ret = proc.wait()
    assert ret == 0


def put(local_path, remote_path, img, remote_path_mkdir_p=False):
    # Debugfs doesn't produce error if a file doesn't exist, so let's check that first.
    assert os.path.exists(local_path), f"\"{local_path}\" doesn't exist"

    return _put_common(
        EXT4_PUT,
        local_path,
        remote_path,
        img,
        remote_path_mkdir_p=remote_path_mkdir_p,
    )


def symlink(target, remote_path, img, remote_path_mkdir_p=False):
    return _put_common(
        EXT4_SYMLINK,
        target,
        remote_path,
        img,
        remote_path_mkdir_p=remote_path_mkdir_p,
    )


def _get_offset(img: str, partition: int = 2) -> int:
    output = subprocess.check_output(["partx", "-sgo", "START", img])
    lines = output.decode().split("\n")
    if len(lines) < partition:
        raise ValueError(
            f"partition number {partition} out of bounds: image only has {len(lines)} partitions"
        )
    return int(lines[partition - 1]) * 512
