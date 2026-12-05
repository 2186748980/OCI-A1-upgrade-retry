import os, datetime
import oci
config = oci.config.from_file(file_location=os.path.expanduser("~/.oci/config"))
tenancy = config["tenancy"]
print("region:", config.get("region"))
# 1) instance shape check (read-only)
cc = oci.core.ComputeClient(config)
# find instance by display name search via list_instances in compartment = tenancy root? use compartment_id=tenancy
insts = cc.list_instances(compartment_id=tenancy).data
for i in insts:
    print("instance:", i.display_name, "| lifecycle:", i.lifecycle_state, "| shape:", i.shape)
    if i.shape_config:
        print("  ocpus:", i.shape_config.ocpus, "memory_gbs:", i.shape_config.memory_in_gbs)
# 2) usage API, daily, Dec 1-4 2026 (UTC), group by service
uc = oci.usage_api.UsageapiClient(config)
def fmt(d): return d.strftime("%Y-%m-%d")
start = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
end = datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc)
details = oci.usage_api.models.RequestSummarizedUsagesDetails(
    tenant_id=tenancy,
    time_usage_started=start,
    time_usage_ended=end,
    granularity="DAILY",
    group_by=["service"],
)
resp = uc.request_summarized_usages(details)
for item in resp.data.items or []:
    amt = item.computed_amount
    print(f"usage {item.time_usage_started.date()} | {item.service} | computed_amount={amt} {item.currency} | computed_quantity={item.computed_quantity} {item.unit}")
print("usage items:", len(resp.data.items or []))
