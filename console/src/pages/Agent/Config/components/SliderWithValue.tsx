import { NumberSlider } from "@/components/interaction/NumberSlider";

interface SliderWithValueProps {
  id?: string;
  label?: string;
  value?: number;
  min?: number;
  max?: number;
  step?: number;
  marks?: Record<number, string>;
  onChange?: (value: number) => void;
}

export function SliderWithValue({ id, ...props }: SliderWithValueProps) {
  return <NumberSlider {...props} stepper={props.label ? { id } : undefined} />;
}
