"""
grab_a1_gh.py — GitHub Actions version of the A1 grabber.
Runs on a cron schedule; credentials come from repo secrets (env vars).
On success (or if the instance already exists) it sends a Telegram message
and disables its own workflow so it never runs again.
"""
import os
import sys
import tempfile
from datetime import datetime

import oci
import requests

DISPLAY_NAME = "finance-server-a1"
OCPUS        = 4
MEMORY_GB    = 24
SSH_KEY      = ("ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQDOMQc5PGHNdqmNmOUvmf1kn9xXqM6bdhqs8"
                "PvQB4wzpdQEbZ6L2BoqXbjfj+Z/8eF3c3MKM43/bAHkGqyXApcHf+7pcaIZhScgG78Z9bwTw8"
                "TUi2yOlzqGIHvERHD9ZBWje6Le6nm03vHpmkCsW69l56T3X6frSWT1G8Tu+igCPtNba/l1yCG"
                "aOZlQJoY1+4WBj8RkCjSj8+rg4YJl9ugVJE6nWYzRcfs+CmA66KxO3V7LnnK51QW0NLSybbr/"
                "xGO3rZmxvs7n2FYrXggYsOj11nvvLG2BaPgWtuZiVdwXIgWtk2iomuRZoQCqU0ptOt96Td64c"
                "bAgLN/bXDkdipNJ")


def log(msg):
    print("[{0}] {1}".format(datetime.utcnow().strftime("%H:%M:%S"), msg), flush=True)


def telegram(text):
    tok, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if tok and chat:
        try:
            requests.post("https://api.telegram.org/bot{0}/sendMessage".format(tok),
                          json={"chat_id": chat, "text": text}, timeout=10)
        except Exception as e:
            log("telegram failed: {0}".format(e))


def disable_workflow():
    """Stop future scheduled runs once the job is done."""
    repo, token = os.getenv("GH_REPO"), os.getenv("GH_TOKEN")
    if not (repo and token):
        return
    try:
        r = requests.put(
            "https://api.github.com/repos/{0}/actions/workflows/grab.yml/disable".format(repo),
            headers={"Authorization": "Bearer " + token,
                     "Accept": "application/vnd.github+json"}, timeout=15)
        log("workflow disable: HTTP {0}".format(r.status_code))
    except Exception as e:
        log("workflow disable failed: {0}".format(e))


def main():
    key_file = tempfile.NamedTemporaryFile(mode="w", suffix=".pem", delete=False)
    key_file.write(os.environ["OCI_PRIVATE_KEY"])
    key_file.close()
    cfg = {
        "user":        os.environ["OCI_USER"],
        "fingerprint": os.environ["OCI_FINGERPRINT"],
        "tenancy":     os.environ["OCI_TENANCY"],
        "region":      os.environ["OCI_REGION"],
        "key_file":    key_file.name,
    }
    oci.config.validate_config(cfg)
    tenancy = cfg["tenancy"]
    compute = oci.core.ComputeClient(cfg)
    network = oci.core.VirtualNetworkClient(cfg)
    ident   = oci.identity.IdentityClient(cfg)

    existing = compute.list_instances(compartment_id=tenancy, display_name=DISPLAY_NAME).data
    live = [i for i in existing if i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    if live:
        inst = live[0]
        log("instance already exists: {0}".format(inst.lifecycle_state))
        ip = ""
        try:
            vnics = compute.list_vnic_attachments(compartment_id=tenancy, instance_id=inst.id).data
            if vnics:
                ip = network.get_vnic(vnics[0].vnic_id).data.public_ip or ""
        except Exception:
            pass
        telegram("🎉 Oracle A1 instance '{0}' exists! State: {1}. Public IP: {2}\n"
                 "GitHub auto-retry disabled.".format(DISPLAY_NAME, inst.lifecycle_state, ip or "pending"))
        disable_workflow()
        return

    ads = [a.name for a in ident.list_availability_domains(tenancy).data]
    images = compute.list_images(
        compartment_id=tenancy, operating_system="Oracle Linux",
        operating_system_version="9", shape="VM.Standard.A1.Flex",
        sort_by="TIMECREATED", sort_order="DESC").data
    if not images:
        log("no compatible image"); sys.exit(1)
    subnets = network.list_subnets(compartment_id=tenancy).data
    if not subnets:
        log("no subnet"); sys.exit(1)

    for ad in ads:
        try:
            details = oci.core.models.LaunchInstanceDetails(
                availability_domain=ad,
                compartment_id=tenancy,
                display_name=DISPLAY_NAME,
                shape="VM.Standard.A1.Flex",
                shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                    ocpus=OCPUS, memory_in_gbs=MEMORY_GB),
                image_id=images[0].id,
                create_vnic_details=oci.core.models.CreateVnicDetails(
                    subnet_id=subnets[0].id, assign_public_ip=True),
                metadata={"ssh_authorized_keys": SSH_KEY},
            )
            inst = compute.launch_instance(details).data
            log("SUCCESS in {0}: {1}".format(ad, inst.id))
            telegram("🎉 Oracle A1 instance '{0}' (4 OCPU / 24 GB) is being created in {1}!\n"
                     "Check Compute → Instances for the public IP in ~2 min.\n"
                     "GitHub auto-retry disabled.".format(DISPLAY_NAME, ad))
            disable_workflow()
            return
        except oci.exceptions.ServiceError as e:
            if e.status == 500 and "Out of host capacity" in str(e.message):
                log("{0}: out of capacity".format(ad))
            else:
                log("{0}: {1} {2}".format(ad, e.status, e.message))
        except Exception as e:
            log("{0}: {1}".format(ad, e))


if __name__ == "__main__":
    main()
