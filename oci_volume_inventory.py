#!/usr/bin/env python3
"""
List OCI block volumes and boot volumes in a region across accessible
compartments, including creator information from Audit when available.

Example:
  python3 oci_volume_inventory.py --region us-ashburn-1 --output volumes.csv
  python3 oci_volume_inventory.py --region us-ashburn-1 --compartment-id ocid1.compartment.oc1..example
  python3 oci_volume_inventory.py --region us-ashburn-1 --auth instance_principal
"""

import argparse
import csv
from pathlib import Path
from datetime import datetime, timedelta, timezone

import oci
from oci.exceptions import ServiceError


CREATE_EVENT_NAMES = {
    "block": ("CreateVolume",),
    "boot": ("CreateBootVolume",),
}


def parse_args():
    parser = argparse.ArgumentParser(
        description="Inventory OCI block and boot volumes in accessible compartments for one region."
    )
    parser.add_argument(
        "--region",
        required=True,
        help="OCI region to query, for example us-ashburn-1.",
    )
    parser.add_argument(
        "--config-file",
        default=oci.config.DEFAULT_LOCATION,
        help=f"OCI config file path. Default: {oci.config.DEFAULT_LOCATION}",
    )
    parser.add_argument(
        "--profile",
        default=oci.config.DEFAULT_PROFILE,
        help=f"OCI config profile. Default: {oci.config.DEFAULT_PROFILE}",
    )
    parser.add_argument(
        "--auth",
        choices=("api_key", "instance_principal"),
        default="api_key",
        help="Authentication method. Default: api_key.",
    )
    parser.add_argument(
        "--compartment-id",
        help=(
            "Root compartment OCID to scan, including all accessible active "
            "subcompartments. Default: tenancy root compartment."
        ),
    )
    parser.add_argument(
        "--audit-lookback-days",
        type=int,
        default=365,
        help="Maximum number of days to search Audit for creator information. Default: 365.",
    )
    parser.add_argument(
        "--output",
        help="CSV output file path. Default: oci_volume_inventory_<region>.csv",
    )
    return parser.parse_args()


def list_all(fn, *args, **kwargs):
    return oci.pagination.list_call_get_all_results(fn, *args, **kwargs).data


def safe_list_all(fn, *args, **kwargs):
    try:
        return list_all(fn, *args, **kwargs)
    except ServiceError as exc:
        if exc.status in (401, 403, 404):
            return []
        raise


def load_config_and_signer(args):
    if args.auth == "instance_principal":
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        return {"region": args.region}, signer, signer.tenancy_id

    config = oci.config.from_file(args.config_file, args.profile)
    config["region"] = args.region
    return config, None, config["tenancy"]


def create_client(client_class, config, signer):
    if signer:
        return client_class(config, signer=signer)
    return client_class(config)


def get_root_compartment_name(identity_client, tenancy_id, root_compartment_id):
    try:
        if root_compartment_id == tenancy_id:
            return identity_client.get_tenancy(tenancy_id).data.name
        return identity_client.get_compartment(root_compartment_id).data.name
    except ServiceError as exc:
        if exc.status in (401, 403, 404):
            return root_compartment_id
        raise


def get_accessible_compartment_scope(identity_client, tenancy_id, root_compartment_id):
    root_name = get_root_compartment_name(identity_client, tenancy_id, root_compartment_id)

    child_compartments = list_all(
        identity_client.list_compartments,
        root_compartment_id,
        compartment_id_in_subtree=True,
        access_level="ACCESSIBLE",
        lifecycle_state="ACTIVE",
    )

    compartment_ids = [root_compartment_id]
    compartment_ids.extend(compartment.id for compartment in child_compartments)

    compartment_paths = {root_compartment_id: root_name or root_compartment_id}
    unresolved = {compartment.id: compartment for compartment in child_compartments}

    while unresolved:
        made_progress = False

        for compartment_id, compartment in list(unresolved.items()):
            parent_id = compartment.compartment_id
            if parent_id not in compartment_paths:
                continue

            compartment_paths[compartment_id] = (
                f"{compartment_paths[parent_id]}:{compartment.name}"
            )
            del unresolved[compartment_id]
            made_progress = True

        if made_progress:
            continue

        for compartment_id, compartment in unresolved.items():
            compartment_paths[compartment_id] = compartment.name or compartment_id
        break

    return compartment_ids, compartment_paths


def attachment_target(attachment):
    instance_id = getattr(attachment, "instance_id", None)
    lifecycle_state = getattr(attachment, "lifecycle_state", None)
    attachment_id = getattr(attachment, "id", None)
    return {
        "attachment_id": attachment_id or "",
        "instance_id": instance_id or "",
        "attachment_state": lifecycle_state or "",
    }


def get_block_volume_attachments(compute_client, compartments):
    attachments_by_volume_id = {}

    for compartment_id in compartments:
        attachments = safe_list_all(
            compute_client.list_volume_attachments,
            compartment_id=compartment_id,
        )
        for attachment in attachments:
            volume_id = getattr(attachment, "volume_id", None)
            if not volume_id:
                continue
            attachments_by_volume_id.setdefault(volume_id, []).append(
                attachment_target(attachment)
            )

    return attachments_by_volume_id


def get_boot_volume_attachments(compute_client, availability_domains, compartments):
    attachments_by_volume_id = {}

    for availability_domain in availability_domains:
        for compartment_id in compartments:
            attachments = safe_list_all(
                compute_client.list_boot_volume_attachments,
                availability_domain=availability_domain,
                compartment_id=compartment_id,
            )
            for attachment in attachments:
                boot_volume_id = getattr(attachment, "boot_volume_id", None)
                if not boot_volume_id:
                    continue
                attachments_by_volume_id.setdefault(boot_volume_id, []).append(
                    attachment_target(attachment)
                )

    return attachments_by_volume_id


def get_automatic_creator_tags(volume):
    defined_tags = getattr(volume, "defined_tags", None) or {}
    oracle_tags = defined_tags.get("Oracle-Tags") or {}

    created_by = oracle_tags.get("CreatedBy") or oracle_tags.get("CreatedByUser")
    created_on = oracle_tags.get("CreatedOn")

    return created_by or "", created_on or ""


def event_matches_volume(event, volume_id, wanted_event_names):
    data = getattr(event, "data", None)
    if not data:
        return False

    event_name = getattr(data, "event_name", None) or ""
    event_type = getattr(event, "event_type", None) or ""

    if not any(name in event_name or name in event_type for name in wanted_event_names):
        return False

    if getattr(data, "resource_id", None) == volume_id:
        return True

    response = getattr(data, "response", None)
    payload = getattr(response, "payload", None) if response else None

    if isinstance(payload, dict) and payload.get("id") == volume_id:
        return True

    request = getattr(data, "request", None)
    request_payload = getattr(request, "payload", None) if request else None

    if isinstance(request_payload, dict) and request_payload.get("id") == volume_id:
        return True

    return False


def get_creator_from_audit(audit_client, compartment_id, volume_id, volume_kind, time_created, lookback_days):
    if not time_created:
        return "", "", "", "NO_CREATE_TIME"

    now = datetime.now(timezone.utc)
    created_time = time_created
    if created_time.tzinfo is None:
        created_time = created_time.replace(tzinfo=timezone.utc)

    if created_time < now - timedelta(days=lookback_days):
        return "", "", "", "AUDIT_LOOKBACK_EXCEEDED"

    time_start = created_time - timedelta(hours=2)
    time_end = min(created_time + timedelta(hours=24), now)

    events = safe_list_all(
        audit_client.list_events,
        compartment_id,
        time_start,
        time_end,
    )

    for event in events:
        if not event_matches_volume(event, volume_id, CREATE_EVENT_NAMES[volume_kind]):
            continue

        data = event.data
        identity = getattr(data, "identity", None)

        return (
            getattr(identity, "principal_name", "") if identity else "",
            getattr(identity, "principal_id", "") if identity else "",
            event.event_time.isoformat() if event.event_time else "",
            "AUDIT",
        )

    return "", "", "", "AUDIT_NOT_FOUND"


def get_creator(audit_client, volume, volume_kind, lookback_days):
    tag_created_by, tag_created_on = get_automatic_creator_tags(volume)
    if tag_created_by:
        return tag_created_by, "", tag_created_on, "ORACLE_TAGS"

    return get_creator_from_audit(
        audit_client=audit_client,
        compartment_id=volume.compartment_id,
        volume_id=volume.id,
        volume_kind=volume_kind,
        time_created=volume.time_created,
        lookback_days=lookback_days,
    )


def build_volume_row(region, volume_kind, volume, attachments, creator, compartment_paths):
    creator_name = creator[0]

    active_attachments = [
        attachment
        for attachment in attachments
        if attachment["attachment_state"] and attachment["attachment_state"] != "DETACHED"
    ]

    if active_attachments:
        attached_state = "ATTACHED"
        instance_ids = ";".join(a["instance_id"] for a in active_attachments if a["instance_id"])
        attachment_states = ";".join(a["attachment_state"] for a in active_attachments if a["attachment_state"])
    else:
        attached_state = "DETACHED"
        instance_ids = ""
        attachment_states = ";".join(a["attachment_state"] for a in attachments if a["attachment_state"])

    return {
        "region": region,
        "volume_type": volume_kind,
        "volume_name": volume.display_name,
        "volume_ocid": volume.id,
        "compartment_path": compartment_paths.get(volume.compartment_id, volume.compartment_id),
        "compartment_ocid": volume.compartment_id,
        "availability_domain": volume.availability_domain,
        "lifecycle_state": volume.lifecycle_state,
        "size_gbs": getattr(volume, "size_in_gbs", ""),
        "time_created": volume.time_created.isoformat() if volume.time_created else "",
        "created_by": creator_name,
        "attachment_status": attached_state,
        "attachment_states": attachment_states,
        "compute_instance_ocids": instance_ids,
    }


def write_csv(output_path, fieldnames, rows):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    args = parse_args()
    output_path = args.output or f"oci_volume_inventory_{args.region}.csv"
    config, signer, tenancy_id = load_config_and_signer(args)
    root_compartment_id = args.compartment_id or tenancy_id

    identity_client = create_client(oci.identity.IdentityClient, config, signer)
    blockstorage_client = create_client(oci.core.BlockstorageClient, config, signer)
    compute_client = create_client(oci.core.ComputeClient, config, signer)
    audit_client = create_client(oci.audit.AuditClient, config, signer)

    compartments, compartment_paths = get_accessible_compartment_scope(
        identity_client,
        tenancy_id,
        root_compartment_id,
    )
    availability_domains = [
        ad.name for ad in list_all(identity_client.list_availability_domains, tenancy_id)
    ]

    block_attachments = get_block_volume_attachments(compute_client, compartments)
    boot_attachments = get_boot_volume_attachments(
        compute_client,
        availability_domains,
        compartments,
    )

    fieldnames = [
        "region",
        "volume_type",
        "volume_name",
        "volume_ocid",
        "compartment_path",
        "compartment_ocid",
        "availability_domain",
        "lifecycle_state",
        "size_gbs",
        "time_created",
        "created_by",
        "attachment_status",
        "attachment_states",
        "compute_instance_ocids",
    ]

    rows = []

    for compartment_id in compartments:
        block_volumes = safe_list_all(
            blockstorage_client.list_volumes,
            compartment_id=compartment_id,
        )
        for volume in block_volumes:
            creator = get_creator(
                audit_client,
                volume,
                "block",
                args.audit_lookback_days,
            )
            rows.append(
                build_volume_row(
                    args.region,
                    "block",
                    volume,
                    block_attachments.get(volume.id, []),
                    creator,
                    compartment_paths,
                )
            )

    for availability_domain in availability_domains:
        for compartment_id in compartments:
            boot_volumes = safe_list_all(
                blockstorage_client.list_boot_volumes,
                availability_domain=availability_domain,
                compartment_id=compartment_id,
            )
            for volume in boot_volumes:
                creator = get_creator(
                    audit_client,
                    volume,
                    "boot",
                    args.audit_lookback_days,
                )
                rows.append(
                    build_volume_row(
                        args.region,
                        "boot",
                        volume,
                        boot_attachments.get(volume.id, []),
                        creator,
                        compartment_paths,
                    )
                )

    write_csv(output_path, fieldnames, rows)
    print(f"Wrote {len(rows)} volume records to {output_path}")


if __name__ == "__main__":
    main()
