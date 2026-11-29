"""Domain plugins extend SIA with non-software organizations (Stage 5+).

A plugin provides: simulated/real adapters, a capability->tool catalog,
deterministic policy enforcement at the tool layer, and persona prompt
builders. Plugins never add agent classes - workers stay generic BaseAgent
instances parameterized by OrganizationSpec data.
"""
