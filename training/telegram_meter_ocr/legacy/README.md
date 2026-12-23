# Crop-only meter OCR

Run commands from `training/telegram_meter_ocr/` with the training environment activated. Install pandas alongside the packages in `requirements-yolo.txt` for these older scripts.

Open [test_model.ipynb](../notebooks/test_model.ipynb) to check two meter rows or [test_meter_ocr.ipynb](../notebooks/test_meter_ocr.ipynb) for a single row or a folder. Use [the full-photo workflow](../README.md) for uncropped photos.

`dataset/meter_readings.csv` indexes 25 cropped meter displays and their pilot
readings. Some labels conflict with the photos. Use `dataset/display_labels.csv`
for the full-photo workflow.

## Step-by-step training

`train_meter_ocr.ipynb` trains on complete meter-row crops. A dataset of
isolated digits can be used to train a separate per-digit classifier.

If one photo contains the room sign, water meter, and electricity meter, crop
it into three separate images first:

- one room-sign image for RoomRent's existing room-number OCR;
- one water meter-row image with only the four whole-number digits;
- one electricity meter-row image with only the five whole-number digits.

The sequence trainer uses only the water and electricity row images. It does
not train room-sign recognition. File names do not need to contain `water`,
`electricity`, or the room number. `dataset/meter_readings.csv` identifies the kind and
verified reading.

1. **Prepare meter crops.** From each authorized full meter photo, crop only
   the whole-number digit row. Straighten it, enlarge it, and adjust
   brightness/contrast if needed. Save the crop under `dataset/images/`, for example
   `dataset/images/electricity_001.jpg` or `dataset/images/water_001.jpg`.
2. **Verify the reading.** Check the crop against the physical meter. Keep
   all leading zeroes. Electricity readings have five digits; water readings
   have four. Do not include a decimal wheel or punctuation.
3. **Add a row to `dataset/meter_readings.csv`.** Each row is:

   ```csv
   image_path,meter_kind,reading,meter_group,split
   images/electricity_001.jpg,electricity,02594,meter_a,train
   images/water_001.jpg,water,0075,meter_b,validation
   ```

   `meter_group` is an anonymous ID for the physical meter. Keep every image
   from the same meter in one split. Use `train`, `validation`, and `test`.
   Do not put test images in training or validation.
4. **Collect enough examples.** Include several different meters, lighting
   conditions, angles, distances, and wear levels. A small set can test the
   flow, but it is not enough to prove that the model is safe for live use.
5. **Choose a trainer.** For sequence recognition, open
   [train_meter_ocr.ipynb](../notebooks/train_meter_ocr.ipynb). For the fixed-position
   pilot, use the command below. Keep `legacy/`, `notebooks/` and `dataset/` together
   in Drive if you use Colab.
6. **Run the fixed-position trainer** with a fresh output directory.

   ```sh
   python -m legacy.train_meter_position --data-dir dataset \
     --output-dir runs/crop-pilot --epochs 100 --batch-size 16 --train-all
   ```

   This saves `runs/crop-pilot/meter_position_all.pt`. The trainer fits and evaluates
   on all 25 crops with `--train-all`, so the result measures fit to the pilot set.
7. **Check the result.** The test result must be reviewed by meter kind and
   by the complete reading. A target of 95% is only a benchmark, not a safety
   guarantee. If the model misses, inspect the crop and label, add more varied
   examples, and retrain. Keep manual confirmation before deployment.
8. **Test a crop.** The default checkpoint is `models/meter_position_all.pt`.
   To test the new run, pass its path explicitly.

   ```sh
   python -m legacy.test_meter_ocr dataset/images/meter_crops/IMG_8419_electricity.jpg \
     --kind electricity --expected 01027 --checkpoint runs/crop-pilot/meter_position_all.pt
   ```

The sequence notebook uses its own checkpoint, `models/meter_crnn.pt`. Its final
section evaluates the test rows or one selected crop. Neither workflow changes
RoomRent's live OCR.

## Meter-reading images

- `image_path`: path to a crop containing the whole-number digit row, relative
  to `dataset/`.
- `meter_kind`: `electricity` or `water`.
- `reading`: the full visible whole-number reading in Western digits, retaining
  leading zeroes. Use five digits for electricity and four for water. Exclude
  decimal wheels, units, and punctuation.
- `meter_group`: a de-identified ID for the physical meter. Keep all images
  from the same meter in the same split.
- `split`: `train`, `validation`, or `test`.

For each authorized meter photo, locate the display, crop and straighten the
whole-number row, then enlarge it and adjust brightness/contrast as needed.
Verify the reading against the physical meter before labeling. Leave unclear
examples out rather than guessing. Keep the original photo separately if
authorized, but use the crop as the model input. Brightness, contrast, and
other training augmentations should be generated from the crop, not treated as
independent examples with different labels.

Keep crops from the same physical meter and source photo in one split to avoid
leaking near-identical examples between training and evaluation. Use
de-identified filenames. Do not include Telegram chat details, account
identifiers, room signs, or unrelated personal information. Only add images
that are authorized for model training.

A general 0–9 dataset can help train a digit classifier, but it does not teach
the model to find a meter display or read a full row, and its digit style may
differ from mechanical meter wheels. RoomRent currently sends meter-row crops
to RapidOCR's sequence recognizer. A standalone digit classifier needs
localization/segmentation and a compatible inference path before it can replace
that recognizer. Evaluate on held-out meter photos before changing the Telegram
flow.
