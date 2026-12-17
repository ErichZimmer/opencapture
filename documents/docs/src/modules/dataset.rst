Dataset Writer and Reader
=========================

Write lossless grayscale TIFF datasets with atomic CSV frame indexing and
read saved frames back as NumPy arrays.

.. currentmodule:: opencapture.dataset

.. autoclass:: RunDataset
   :members: initialize_images, save_frame, write_yaml, validate_pixels, close

.. autofunction:: read_frame
