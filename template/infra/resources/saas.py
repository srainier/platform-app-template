# SaaS resources are not created by Pulumi.
#
# Clerk, Flagsmith, Sentry and Honeycomb credentials come from the platform's
# shared set (platform-infra `default_*` stack outputs) unless this app sets its
# own in Pulumi config; see resources/config.py. Either way Pulumi injects them
# into App Platform. They are never GitHub Actions secrets.
