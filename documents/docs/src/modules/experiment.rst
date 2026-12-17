Experiment Planning
===================

Load, validate, and freeze Experiment YAML v2 files or saved workspace
projects into immutable ``CapturePlan`` snapshots.

.. currentmodule:: opencapture.experiment

.. autoclass:: CapturePlan
   :members:

.. autofunction:: load_experiment

.. autofunction:: load_project_plan

.. autofunction:: resolve_experiment

Validation errors
-----------------

.. currentmodule:: opencapture.validation

.. autoexception:: ProjectError
   :members:
