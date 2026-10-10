# Shipped by the `patched` method's payload.
shed = config["solving"]["options"]["load_shedding"]


rule patched:
    output:
        "results/patched.txt",
    script:
        "../scripts/patched_helper.py"
