#!/bin/sh
# Builds my-agent.jar with only the JDK (no Maven needed). Run from the repo root.
set -e
rm -rf java-launcher/out && mkdir -p java-launcher/out
javac --release 17 -d java-launcher/out java-launcher/src/EvalMain.java
printf 'Main-Class: EvalMain\n' > java-launcher/manifest.txt
jar cfm my-agent.jar java-launcher/manifest.txt -C java-launcher/out .
echo "built my-agent.jar"
