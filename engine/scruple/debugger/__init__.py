"""See why an agent lost money in a simulated world, and keep it from happening again.

A run of `scruple.world` becomes a timeline. Any step can be branched with one thing changed, two
runs can be compared, and a production incident becomes a scenario. `types` holds the shared
records. The modules are imported by name, so a release check does not load the web server."""
