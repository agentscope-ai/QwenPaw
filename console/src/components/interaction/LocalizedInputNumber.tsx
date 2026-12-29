import {
  forwardRef,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  type ComponentRef,
} from "react";
import { InputNumber as AntNumber, type InputNumberProps } from "antd";
import { useTranslation } from "react-i18next";

type NumberRef = ComponentRef<typeof AntNumber>;

// rc-input-number hardcodes its two button labels, even under ConfigProvider.
// Keep the native steppers, keyboard behavior and Form ref intact.
export const InputNumber = forwardRef<NumberRef, InputNumberProps<number>>(
  function InputNumber(props, ref) {
    const input = useRef<NumberRef>(null);
    const { t } = useTranslation();
    useImperativeHandle(ref, () => input.current!);
    useLayoutEffect(() => {
      const root = input.current?.nativeElement;
      if (!root) return;
      for (const [direction, label] of [
        ["up", t("common.increase")],
        ["down", t("common.decrease")],
      ]) {
        root
          .querySelector(`[role="button"][class*="-handler-${direction}"]`)
          ?.setAttribute("aria-label", label);
      }
    }, [t, props.controls, props.disabled, props.readOnly]);
    return <AntNumber {...props} ref={input} />;
  },
);
