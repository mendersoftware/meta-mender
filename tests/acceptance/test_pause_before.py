#!/usr/bin/python
# Copyright 2026 Northern.tech AS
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

import json
import os
import subprocess
import tempfile
import time

import pytest

from mock_server import (
    MENDER_CONF,
    cleanup_deployment_response,
    prepare_deployment_response,
    setup_mock_server,
    wait_for_finished_deployment,
)
from utils.common import (
    bootenv_tools,
    cleanup_mender_state,
    determine_active_passive_part,
    get_worker_index,
    manual_uboot_commit,
    put_no_sftp,
    reboot,
    run_after_connect,
)

# The mock server only accepts status reports for hexadecimal deployment IDs.
DEPLOYMENT_ID = "7e49d892-d5a0-11eb-a6ff-23a7bacac256"
DEPLOYMENT_RESPONSE = "/data/mender-mock-server-deployment-header.json"

BOOT_ID = "cat /proc/sys/kernel/random/boot_id"


def set_pause_before(connection, states):
    # The mock server setup polls far less often than we need.
    conf = {
        **json.loads(MENDER_CONF),
        "UpdatePollIntervalSeconds": 5,
        "PauseBefore": states,
    }
    with tempfile.NamedTemporaryFile("w") as fd:
        json.dump(conf, fd)
        fd.flush()
        put_no_sftp(fd.name, connection, remote="/data/etc/mender/mender.conf")


def start_client_and_wait_for_pause(connection, state):
    """The client is not started at boot in the test image, so this is also what
    restores the pause after a reboot."""

    connection.run("systemctl start mender-authd mender-updated")

    deadline = time.time() + 1200
    while time.time() < deadline:
        result = connection.run(
            f"journalctl -b --unit mender-updated | grep 'Pausing deployment before {state}'",
            warn=True,
        )
        if result.exited == 0:
            return
        # The mock server removes the deployment when it gets the final status.
        result = connection.run(f"test -e {DEPLOYMENT_RESPONSE}", warn=True)
        assert result.exited == 0, f"The deployment ended before the {state} pause"
        time.sleep(5)
    pytest.fail(f"The deployment was not paused before {state}")


@pytest.mark.usefixtures("setup_board", "bitbake_path")
@pytest.mark.not_for_machine("vexpress-qemu-flash")
class TestPauseBefore:
    @pytest.mark.min_mender_version("5.3.0")
    def test_paused_update_survives_reboots(
        self,
        request,
        successful_image_update_mender,
        bitbake_variables,
        connection,
        http_server,
        setup_mock_server,
    ):
        """Test that the bootloader does not roll back a rootfs update when the
        device reboots while the deployment is paused. Each pause is rebooted
        twice, since it is the second boot of an uncommitted update that the
        bootloader rolls back."""

        active_before, passive_before = determine_active_passive_part(
            bitbake_variables, connection
        )

        bootenv_print, bootenv_set = bootenv_tools(connection)

        def assert_uncommitted(active_part, bootcount):
            active, _ = determine_active_passive_part(bitbake_variables, connection)
            assert active == active_part
            output = connection.run(
                f"{bootenv_print} upgrade_available; {bootenv_print} bootcount"
            ).stdout
            assert output.split() == ["upgrade_available=1", f"bootcount={bootcount}"]

        def reboot_twice_while_paused(state):
            for _ in range(2):
                reboot(connection)
                assert_uncommitted(passive_before, bootcount=1)

                start_client_and_wait_for_pause(connection, state)
                assert_uncommitted(passive_before, bootcount=0)

        artifact_dir = tempfile.TemporaryDirectory()
        os.symlink(
            successful_image_update_mender,
            os.path.join(artifact_dir.name, "image.mender"),
        )
        artifact_server = subprocess.Popen(
            ["python3", "-m", "http.server", str(8000 + get_worker_index())],
            cwd=artifact_dir.name,
        )

        try:
            connection.run("mender-auth bootstrap --forcebootstrap")

            set_pause_before(connection, ["ArtifactReboot", "ArtifactCommit"])
            # The mock server runs on the device and serves artifacts from the
            # data partition, which a rootfs artifact barely fits on (128 MB by
            # default), so serve it from the machine running QEMU instead.
            prepare_deployment_response(
                connection,
                successful_image_update_mender,
                bitbake_variables["MENDER_DEVICE_TYPE"],
                deployment_id=DEPLOYMENT_ID,
                artifact_uri=f"http://{http_server}/image.mender",
            )

            start_client_and_wait_for_pause(connection, "ArtifactReboot")
            assert_uncommitted(active_before, bootcount=0)

            reboot_twice_while_paused("ArtifactReboot")

            # Lift the first pause. The client continues with ArtifactReboot,
            # which reboots the device.
            boot_id = connection.run(BOOT_ID).stdout
            set_pause_before(connection, ["ArtifactCommit"])
            connection.run("systemctl restart mender-updated", warn=True)

            deadline = time.time() + 600
            while run_after_connect(BOOT_ID, connection) == boot_id:
                assert time.time() < deadline, "The client did not reboot the device"
                time.sleep(5)
            assert_uncommitted(passive_before, bootcount=1)

            start_client_and_wait_for_pause(connection, "ArtifactCommit")
            assert_uncommitted(passive_before, bootcount=0)

            reboot_twice_while_paused("ArtifactCommit")

            # Lift the second pause. The client commits the update, and the mock
            # server removes the deployment when it gets the final status.
            set_pause_before(connection, [])
            connection.run("systemctl restart mender-updated")

            wait_for_finished_deployment(connection, timeout=300)

            active, _ = determine_active_passive_part(bitbake_variables, connection)
            assert active == passive_before
            output = connection.run(f"{bootenv_print} upgrade_available").stdout
            assert output.rstrip("\n") == "upgrade_available=0"

        finally:
            artifact_server.terminate()
            artifact_dir.cleanup()
            connection.run(
                "journalctl --no-pager --unit mender-updated --unit mender-mock-server",
                warn=True,
            )
            cleanup_deployment_response(connection)
            connection.run("systemctl stop mender-updated mender-authd", warn=True)

            # Leave the boot environment usable for the next test if we failed
            # with the update still uncommitted.
            active, _ = determine_active_passive_part(bitbake_variables, connection)
            connection.run(f"{bootenv_set} mender_boot_part {active[-1:]}")
            connection.run(f"{bootenv_set} mender_boot_part_hex {int(active[-1:]):x}")
            manual_uboot_commit(connection)

            cleanup_mender_state(request, connection)
